import { InterestTags } from '../../src/components/InterestTags';
import { PhotoStep } from '../../src/components/PhotoStep';

export default function InterestPhotos() {
  return (
    <PhotoStep
      step="interest-photos"
      path="/me/interest-photos"
      max={6}
      intro="3 to 6 photos of things you love (places, hobbies, food): things, not selfies.">
      <InterestTags />
    </PhotoStep>
  );
}
