/** Shrinking and uploading a photo. The server refuses large ones, so shrink on the phone. */
import { File } from 'expo-file-system';
import { ImageManipulator, SaveFormat } from 'expo-image-manipulator';

import { api } from '../api/client';
import { PhoneError, unwrap } from './submit';

export const MAX_EDGE = 4096;
const JPEG_QUALITY = 0.85;

/** A JPEG copy of the photo with its long edge at most `MAX_EDGE`. */
export async function preparePhoto(uri: string): Promise<string> {
  // Sized from the decoded image: a picker's width and height can ignore EXIF rotation.
  let image = await ImageManipulator.manipulate(uri).renderAsync();
  if (Math.max(image.width, image.height) > MAX_EDGE) {
    const context = ImageManipulator.manipulate(image);
    context.resize(image.width >= image.height ? { width: MAX_EDGE } : { height: MAX_EDGE });
    image = await context.renderAsync();
  }
  return (await image.saveAsync({ format: SaveFormat.JPEG, compress: JPEG_QUALITY })).uri;
}

export type PhotoPath = '/me/profile-photos' | '/me/interest-photos';

export async function uploadPhoto(path: PhotoPath, uri: string) {
  const small = await preparePhoto(uri).catch(() => {
    throw new PhoneError("We couldn't read that photo. Try another one.");
  });
  const form = new FormData();
  // Expo's fetch takes a File, not React Native's `{ uri }` form part.
  form.append('file', new File(small) as unknown as Blob);
  return unwrap(await api.POST(path, { body: { file: '' }, bodySerializer: () => form }));
}
