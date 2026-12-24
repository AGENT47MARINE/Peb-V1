/** Stands in for the network under the real react-native-sse. */
export class FakeXHR {
  static LOADING = 3;
  static DONE = 4;
  static all: FakeXHR[] = [];
  url = '';
  headers: Record<string, string> = {};
  readyState = 0;
  status = 0;
  responseText = '';
  aborted = false;
  onreadystatechange?: () => void;
  onerror?: () => void;
  constructor() {
    FakeXHR.all.push(this);
  }
  open(_method: string, url: string) {
    this.url = url;
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }
  send() {}
  abort() {
    this.aborted = true;
  }
  receive(chunk: string, readyState = 3) {
    this.status = 200;
    this.readyState = readyState;
    this.responseText += chunk;
    this.onreadystatechange?.();
  }
  end(status = 200) {
    this.status = status;
    this.readyState = 4;
    this.onreadystatechange?.();
  }
}

export const liveStreams = () => FakeXHR.all.filter((x) => !x.aborted && x.readyState !== 4);
export const lastStream = () => FakeXHR.all[FakeXHR.all.length - 1];

export function useFakeXhr() {
  const real = global.XMLHttpRequest;
  beforeAll(() => {
    global.XMLHttpRequest = FakeXHR as unknown as typeof XMLHttpRequest;
  });
  afterAll(() => {
    global.XMLHttpRequest = real;
  });
  beforeEach(() => {
    FakeXHR.all = [];
  });
}

export const turn = (idx: number, speaker: 'a' | 'b', text: string, flagged = false) => ({
  id: 100 + idx,
  idx,
  speaker,
  text,
  flagged,
  withheld: false,
  you: 'a' as const,
});

export const sseTurn = (t: { idx: number }) => `id: ${t.idx}\ndata: ${JSON.stringify(t)}\n\n`;
export const sseDone = (status = 'done') => `event: done\ndata: {"you":"a","status":"${status}"}\n\n`;
