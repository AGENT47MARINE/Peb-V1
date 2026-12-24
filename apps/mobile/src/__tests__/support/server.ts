/** A stand-in for the backend under `global.fetch`, keyed by "METHOD /path". */
type Reply = [status: number, body?: unknown];
type Route = Reply | ((request: Request) => Reply | Promise<Reply>);

export const fetchMock = jest.fn<Promise<Response>, [Request]>();
let routes: Record<string, Route> = {};

export function serve(next: Record<string, Route>) {
  routes = { ...routes, ...next };
}

export const requests = () => fetchMock.mock.calls.map(([r]) => `${r.method} ${new URL(r.url).pathname}`);

export const bodyOf = (key: string) => {
  const call = fetchMock.mock.calls.find(([r]) => `${r.method} ${new URL(r.url).pathname}` === key);
  if (!call) throw new Error(`no ${key} request`);
  return call[0].clone().json();
};

export const me = (over: object = {}): Reply => [
  200,
  {
    id: 1,
    username: 'asha',
    first_name: 'Asha',
    ai_mode: 'scout',
    watch_together: true,
    photo_analysis: true,
    onboarding_step: null,
    onboarding_complete: false,
    practice_date_id: null,
    practice_persona: null,
    ...over,
  },
];

export function useFakeServer() {
  const realFetch = global.fetch;
  beforeAll(() => {
    global.fetch = fetchMock as unknown as typeof fetch;
  });
  afterAll(() => {
    global.fetch = realFetch;
  });
  beforeEach(() => {
    routes = {};
    fetchMock.mockReset();
    fetchMock.mockImplementation(async (request) => {
      const key = `${request.method} ${new URL(request.url).pathname}`;
      const route = routes[key];
      if (!route) throw new Error(`unexpected request ${key}`);
      const [status, body] = typeof route === 'function' ? await route(request.clone()) : route;
      return new Response(body === undefined ? null : JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });
    });
  });
}
