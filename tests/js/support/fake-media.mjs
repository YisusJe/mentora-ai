// Fakes of the browser APIs a practice session reaches beyond the page (not a test file): installFakeMedia() puts
// `WebSocket`, `MediaRecorder`, `FileReader`, `Audio` and `navigator.mediaDevices` on globalThis, next to the fakes of
// fake-browser.mjs, and returns the handles a scenario drives them with. Like a browser's, a recorder hands its audio
// over (dataavailable, then stop) a moment after it stops, and stop() on a stopped one does nothing; and an audio plays
// until it is paused (its "pause" a moment later) or a scenario plays it to its end (finish()), which fires "pause" and
// then "ended" with `ended` already true, as a browser does.

// recorderFails: `new MediaRecorder()` throws, as when the microphone is busy or gone.
export function installFakeMedia({ recorderFails = false } = {}) {
  const sockets = [];
  const recorders = [];
  const waitingForMic = [];
  const stream = { id: "fake-stream" };
  let slowMic = false;

  class FakeWebSocket {
    constructor(url) {
      this.url = url;
      this.sent = [];
      sockets.push(this);
      setTimeout(() => this.onopen?.(), 0);
    }

    send(data) { this.sent.push(JSON.parse(data)); }
  }

  // Each recording's audio is the text "recording <n>", n counting the recorders from 1.
  class FakeMediaRecorder {
    #number;

    constructor(source) {
      if (recorderFails) throw new Error("NotSupportedError: the fake microphone cannot record");
      this.stream = source;
      this.state = "inactive";
      this.mimeType = "audio/webm";
      recorders.push(this);
      this.#number = recorders.length;
    }

    start() { this.state = "recording"; }

    stop() {
      if (this.state !== "inactive") this.#finish();
    }

    // The microphone went away: it stops without anyone calling stop().
    stopByItself() { this.#finish(); }

    #finish() {
      this.state = "inactive";
      setTimeout(() => {
        this.ondataavailable?.({ data: new Blob([`recording ${this.#number}`]) });
        this.onstop?.();
      }, 0);
    }
  }

  class FakeFileReader {
    readAsDataURL(blob) {
      blob.arrayBuffer().then((buffer) => {
        this.result = `data:${blob.type};base64,${Buffer.from(buffer).toString("base64")}`;
        this.onload?.();
      });
    }
  }

  // Every audio the page made, in order.
  const audios = [];

  class FakeAudio extends EventTarget {
    constructor(src) {
      super();
      this.src = src;
      this.currentTime = 0;
      this.paused = true;
      this.ended = false;
      audios.push(this);
    }

    play() {
      this.paused = false;
      this.ended = false;
      return Promise.resolve();
    }

    // Like a browser's, its "pause" event comes a moment later, not inside pause().
    pause() {
      if (this.paused) return;
      this.paused = true;
      setTimeout(() => this.dispatchEvent(new Event("pause")), 0);
    }

    // It plays to its end (in a browser, the one task that fires both events).
    finish() {
      this.ended = true;
      this.paused = true;
      this.dispatchEvent(new Event("pause"));
      this.dispatchEvent(new Event("ended"));
    }
  }

  // The microphone answers at once, or, after slowDownMic(), only when grantMic() is called.
  const mediaDevices = {
    getUserMedia: () => (slowMic ? new Promise((resolve) => waitingForMic.push(resolve)) : Promise.resolve(stream)),
  };

  Object.assign(globalThis, { WebSocket: FakeWebSocket, MediaRecorder: FakeMediaRecorder, FileReader: FakeFileReader,
    Audio: FakeAudio });
  globalThis.navigator.mediaDevices = mediaDevices;

  return {
    recorders,
    audios,
    // What the server receives, and a server event for the page (on the last socket).
    sent: () => sockets.at(-1)?.sent ?? [],
    receive: (event) => sockets.at(-1).onmessage({ data: JSON.stringify(event) }),
    // The audio of each turn sent, as its text ("recording 2").
    turns: () => (sockets.at(-1)?.sent ?? []).filter((message) => message.type === "turn")
      .map((message) => Buffer.from(message.audio_b64, "base64").toString()),
    slowDownMic: () => { slowMic = true; },
    grantMic: () => {
      slowMic = false;
      for (const resolve of waitingForMic.splice(0)) resolve(stream);
    },
  };
}
