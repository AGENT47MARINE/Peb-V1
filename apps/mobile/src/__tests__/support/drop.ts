/** The drop's cards, as `GET /drop` sends them. */
const person = (over: object) => ({
  user_id: 3,
  first_name: 'Ravi',
  age: 29,
  distance_band: '2–5 km',
  is_synthetic: false,
  avatar_seed: 'ravi' as string | null,
  photo_url: null as string | null,
  prompts: [] as object[],
  interests: [] as string[],
  ...over,
});

export const trailerItem = (trailer: object = {}, who: object = {}) => ({
  item_id: 7,
  kind: 'trailer',
  person: person(who),
  trailer: {
    trailer_id: 41,
    date_id: 90,
    best_lines: [
      { speaker_name: 'Asha', text: 'Chai first, always' },
      { speaker_name: 'Ravi', text: 'Only if it rains' },
      { speaker_name: 'Asha', text: 'Then we walk' },
    ],
    why_click: 'You both like chai.',
    worth_knowing: 'One of you plans, one does not.',
    icebreaker: 'Ask about the rain.',
    label: "AI-generated from your agents' date",
    ...trailer,
  },
  like_label: 'Interested',
  trailer_ready: false,
  agent_on_date: false,
});

const meera = {
  user_id: 4,
  first_name: 'Meera',
  avatar_seed: 'meera',
  prompts: [{ question: 'My perfect Sunday', answer: 'A long walk' }],
  interests: ['Hiking'],
};

export const plainItem = (item: object = {}, who: object = {}) => ({
  item_id: 8,
  kind: 'plain',
  person: person({ ...meera, ...who }),
  trailer: null,
  like_label: 'Like',
  trailer_ready: false,
  agent_on_date: false,
  ...item,
});

/** A card as `GET /likes-you` sends it: no drop item behind it. */
export const card = (who: object = {}) => ({ person: person(who), like_label: 'Like' });
