import { PhotoStep } from '../../src/components/PhotoStep';

export default function ProfilePhotos() {
  return (
    <PhotoStep
      step="profile-photos"
      path="/me/profile-photos"
      max={3}
      intro="1 to 3 photos of you. They're screened for nudity and not analysed for anything else."
    />
  );
}
