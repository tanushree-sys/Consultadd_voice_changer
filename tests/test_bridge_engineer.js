'use strict';
// Run with: node --test tests/test_bridge_engineer.js
// No browser, microphone, network, packages, or external services are used.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../rvc/realtime/bridge_engineer.html'), 'utf8');
const script = html.match(/<script nonce="__NONCE__">([\s\S]*?)<\/script>/)[1];
const workletScript = script.match(/\/\/ BEGIN MICROPHONE WORKLET[^\n]*\n\s*const MICROPHONE_WORKLET = String\.raw`([\s\S]*?)`;\n\s*\/\/ END MICROPHONE WORKLET/)[1];

function worklet(rate) {
  let Processor;
  const packets = [];
  const scope = {
    sampleRate: rate, currentTime: 0, ArrayBuffer, DataView,
    AudioWorkletProcessor: class {
      constructor() {
        this.port = {postMessage(packet, transfer) {
          assert.equal(transfer[0], packet.pcm);
          packets.push(packet);
        }};
      }
    },
    registerProcessor(name, implementation) {
      assert.equal(name, 'bridge-microphone');
      Processor = implementation;
    }
  };
  vm.runInNewContext(workletScript, scope);
  return {processor: new Processor(), packets, scope};
}
function render(w, samples, chunkSize = 128) {
  for (let offset = 0; offset < samples.length; offset += chunkSize) {
    const input = samples.subarray(offset, offset + chunkSize);
    const output = new Float32Array(input.length).fill(1);
    w.scope.currentTime = offset / w.scope.sampleRate;
    assert.equal(w.processor.process([[input]], [[output]]), true);
    assert.ok(output.every(value => value === 0), 'capture worklet must never produce sidetone');
  }
}
function bytes(w) { return Buffer.concat(w.packets.map(packet => Buffer.from(packet.pcm))); }

for (const rate of [44100, 48000, 96000]) {
  test(`stateful ${rate} Hz resampling has the 48 kHz ratio and exact 960-sample packets`, () => {
    const w = worklet(rate);
    const samples = Float32Array.from({length: rate * 2}, (_, i) => Math.sin(i * .03) * .7);
    render(w, samples);
    const outputCount = w.packets.length * 960 + w.processor.filled;
    const expected = Math.floor((samples.length - 1) * 48000 / rate) + 1;
    assert.equal(outputCount, expected);
    assert.ok(Math.abs(outputCount - samples.length * 48000 / rate) <= 2);
    assert.ok(w.packets.length >= 99);
    for (const packet of w.packets) {
      assert.equal(packet.type, 'packet');
      assert.equal(packet.pcm.byteLength, 1920);
      assert.ok(Number.isFinite(packet.capturedAt));
    }
    const differentlyChunked = worklet(rate);
    render(differentlyChunked, samples, 137);
    assert.deepEqual(bytes(w), bytes(differentlyChunked), 'render-quantum boundaries must not reset phase');
    assert.equal(w.processor.filled, differentlyChunked.processor.filled);
    // Check sample values against interpolation on the continuous input timeline.
    const data = bytes(w);
    const pcm = new DataView(data.buffer, data.byteOffset, data.byteLength);
    for (let j = 0; j < data.byteLength / 2; j += 193) {
      const position = j * rate / 48000;
      const left = Math.floor(position), fraction = position - left;
      const value = samples[left] + ((samples[left + 1] ?? samples[left]) - samples[left]) * fraction;
      const quantized = Math.round(value * (value < 0 ? 32768 : 32767));
      assert.ok(Math.abs(pcm.getInt16(j * 2, true) - quantized) <= 1);
    }
    assert.ok(pcm.byteLength > 0);
  });
}

test('PCM is clipped, finite, mono signed little-endian; stop flushes partial packets', () => {
  const w = worklet(48000);
  const samples = new Float32Array(1000);
  samples.set([-2, -1, -.5, NaN, Infinity, 0, .5, 1, 2]);
  render(w, samples);
  assert.equal(w.packets.length, 1);
  const pcm = new DataView(w.packets[0].pcm);
  assert.deepEqual(Array.from({length: 9}, (_, i) => pcm.getInt16(i * 2, true)),
    [-32768, -32768, -16384, 0, 0, 0, 16384, 32767, 32767]);
  assert.equal(new Uint8Array(w.packets[0].pcm)[1], 128);
  assert.equal(w.processor.filled, 40);
  w.processor.port.onmessage({data: {type: 'stop'}});
  assert.equal(w.processor.filled, 0);
  const silent = new Float32Array(128).fill(1);
  assert.equal(w.processor.process([[new Float32Array(128)]], [[silent]]), false);
  assert.ok(silent.every(value => value === 0));
  assert.equal(w.packets.length, 1);
});

test('worklet with no input produces silence and no packets', () => {
  const w = worklet(44100), output = new Float32Array(128).fill(1);
  assert.equal(w.processor.process([], [[output]]), true);
  assert.equal(w.packets.length, 0);
  assert.ok(output.every(value => value === 0));
});

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
function stream() {
  const track = {readyState: 'live', stops: 0, onended: null,
    stop() { this.stops++; this.readyState = 'ended'; },
    end() { this.readyState = 'ended'; if (this.onended) this.onended(); }};
  return {track, getTracks: () => [track], getAudioTracks: () => [track]};
}
const settle = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };

function browser(options = {}) {
  const elements = Object.fromEntries(['token', 'connect', 'disconnect', 'status', 'consent', 'enable-microphone',
    'mute-microphone', 'microphone-status', 'volume', 'volume-value'].map(id => [id, {
    value: id === 'volume' ? '100' : '', checked: false, disabled: ['disconnect', 'enable-microphone', 'mute-microphone'].includes(id), textContent: ''
  }]));
  const contexts = [], sockets = [], workletNodes = [], mediaRequests = [], streams = [];
  const urls = new Map(), revoked = [], timers = new Map(), listeners = {};
  let urlIndex = 0, timerIndex = 0, now = 0;
  const location = {};
  function setLocation(href) {
    const parsed = new URL(href);
    for (const name of ['href', 'protocol', 'hostname', 'pathname', 'search', 'hash']) location[name] = parsed[name];
  }
  setLocation(options.href || 'https://bridge.test/audio-bridge/engineer?view=1#token=secret-key');
  class BrowserURL extends URL {
    static createObjectURL(blob) { const url = `blob:mock-${++urlIndex}`; urls.set(url, blob); return url; }
    static revokeObjectURL(url) { revoked.push(url); urls.delete(url); }
  }
  class Node {
    constructor(context, kind) {
      this.context = context; this.kind = kind; this.connections = []; this.disconnects = 0;
      context.nodes.push(this);
    }
    connect(target) { this.connections.push(target); return target; }
    disconnect() { this.disconnects++; this.connections = []; }
  }
  function param(value = 0) { return {value, setTargetAtTime(value) { this.value = value; }}; }
  class Context {
    constructor() {
      this.currentTime = 0; this.nodes = []; this.destination = {kind: 'destination'};
      this.closed = 0; this.resumeCount = 0; this.modules = [];
      this.audioWorklet = options.noWorklet ? undefined : {addModule: url => {
        this.modules.push(url); return options.addModule ? options.addModule(this, url) : Promise.resolve();
      }};
      contexts.push(this);
    }
    resume() { this.resumeCount++; return options.resume ? options.resume(this) : Promise.resolve(); }
    close() { this.closed++; return Promise.resolve(); }
    createGain() { const n = new Node(this, 'gain'); n.gain = param(1); return n; }
    createDynamicsCompressor() {
      const n = new Node(this, 'limiter');
      for (const p of ['threshold', 'knee', 'ratio', 'attack', 'release']) n[p] = param();
      return n;
    }
    createMediaStreamSource(stream) { const n = new Node(this, 'microphone'); n.stream = stream; return n; }
    createBuffer(channels, frames, rate) {
      assert.equal(channels, 1); assert.equal(frames, 960); assert.equal(rate, 48000);
      const data = new Float32Array(frames);
      return {duration: frames / rate, getChannelData: () => data};
    }
    createBufferSource() {
      const n = new Node(this, 'playback'); n.stops = 0;
      n.start = time => { n.startTime = time; }; n.stop = () => { n.stops++; };
      return n;
    }
  }
  class WorkletNode extends Node {
    constructor(context, name, configuration) {
      super(context, 'worklet'); this.name = name; this.configuration = configuration;
      this.port = {onmessage: null, sent: [], closed: false,
        postMessage(message) { this.sent.push(message); }, close() { this.closed = true; }};
      workletNodes.push(this);
    }
  }
  class Socket {
    static OPEN = 1;
    constructor(url) { this.url = String(url); this.readyState = 0; this.bufferedAmount = 0; this.sent = []; this.closes = 0; sockets.push(this); }
    send(data) { if (this.readyState !== 1) throw new Error('socket closed'); this.sent.push(data); }
    close() { this.closes++; this.readyState = 3; }
    open() { this.readyState = 1; if (this.onopen) this.onopen(); }
    message(data) { if (this.onmessage) this.onmessage({data: typeof data === 'object' && !(data instanceof ArrayBuffer) ? JSON.stringify(data) : data}); }
    error() { if (this.onerror) this.onerror(); }
    remoteClose() { this.readyState = 3; if (this.onclose) this.onclose(); }
  }
  const scope = {
    document: {getElementById: id => elements[id]}, location,
    history: {replaceState(_state, _title, relative) { setLocation(new URL(relative, location.href).href); }},
    window: {isSecureContext: options.secure !== false, AudioWorkletNode: WorkletNode,
      addEventListener(name, callback) { listeners[name] = callback; }},
    navigator: {mediaDevices: {getUserMedia: constraints => {
      mediaRequests.push(constraints);
      if (options.getUserMedia) return options.getUserMedia(constraints);
      const s = stream(); streams.push(s); return Promise.resolve(s);
    }}},
    AudioContext: Context, AudioWorkletNode: WorkletNode, WebSocket: Socket,
    URL: BrowserURL, URLSearchParams, Blob, ArrayBuffer, DataView, Float32Array,
    performance: {now: () => now},
    setInterval(callback) { const id = ++timerIndex; timers.set(id, callback); return id; },
    clearInterval(id) { timers.delete(id); }
  };
  vm.runInNewContext(script, scope);
  const ready = (allowed = true, ws = sockets.at(-1)) => ws.message({type: 'ready', sample_rate: 48000,
    block_size: 960, encoding: 'pcm_s16le', engineer_microphone_allowed: allowed, role: 'engineer'});
  return {elements, contexts, sockets, workletNodes, mediaRequests, streams, urls, revoked, timers, listeners, location, ready,
    async connect(allowed = true) {
      elements.consent.checked = true;
      await elements.connect.onclick(); sockets.at(-1).open(); ready(allowed); return sockets.at(-1);
    },
    advance(ms) { now += ms; for (const timer of [...timers.values()]) timer(); }
  };
}
function packet(context, capturedAt = context.currentTime) {
  return {data: {type: 'packet', pcm: new ArrayBuffer(1920), capturedAt}};
}
function controls(ws) { return ws.sent.filter(data => typeof data === 'string').map(data => JSON.parse(data)); }
function binary(ws) { return ws.sent.filter(data => data instanceof ArrayBuffer); }

test('disclosed UI, nonce, fragment removal and same-origin role authentication without capture', async () => {
  assert.match(html, /all meeting participants agree/i);
  assert.match(html, /does not record audio/i);
  assert.doesNotMatch(script, /localStorage|sessionStorage|MediaRecorder|fetch\(/);
  assert.equal((html.match(/<script/g) || []).length, 1);
  const b = browser();
  assert.equal(b.elements.token.value, 'secret-key');
  assert.equal(b.location.hash, '');
  b.elements.consent.checked = true;
  await b.elements.connect.onclick();
  assert.equal(b.elements['enable-microphone'].disabled, true);
  await b.elements['enable-microphone'].onclick();
  assert.equal(b.mediaRequests.length, 0);
  const ws = b.sockets[0];
  assert.equal(ws.url, 'wss://bridge.test/audio-bridge/ws');
  assert.equal(ws.sent.length, 0);
  ws.open();
  assert.deepEqual(controls(ws), [{token: 'secret-key', role: 'engineer'}]);
  assert.equal(b.elements['enable-microphone'].disabled, true);
  b.ready();
  assert.equal(b.elements['enable-microphone'].disabled, false);
  assert.equal(b.mediaRequests.length, 0, 'ready must not prompt for microphone permission');
  assert.equal(b.streams.length, 0);
});

test('consent, key and remote HTTPS are required; loopback HTTP is accepted', async () => {
  const b = browser();
  await b.elements.connect.onclick();
  assert.match(b.elements.status.textContent, /consent/i);
  assert.equal(b.contexts.length, 0);
  b.elements.consent.checked = true; b.elements.token.value = ' ';
  await b.elements.connect.onclick();
  assert.equal(b.contexts.length, 0);
  for (const href of ['http://remote.test/audio-bridge/engineer#token=k', 'file:///audio-bridge/engineer#token=k']) {
    const insecure = browser({href}); insecure.elements.consent.checked = true;
    await insecure.elements.connect.onclick();
    assert.equal(insecure.contexts.length, 0);
    assert.match(insecure.elements.status.textContent, /HTTPS/);
  }
  for (const host of ['localhost', '127.0.0.1', '[::1]']) {
    const local = browser({href: `http://${host}:8765/audio-bridge/engineer#token=k`});
    const ws = await local.connect();
    assert.equal(ws.url, `ws://${host}:8765/audio-bridge/ws`);
  }
});

test('host denial, insecure context and missing AudioWorklet disable capture visibly', async () => {
  for (const options of [{allowed: false}, {secure: false}, {noWorklet: true}]) {
    const b = browser(options); await b.connect(options.allowed !== false);
    assert.equal(b.elements['enable-microphone'].disabled, true);
    await b.elements['enable-microphone'].onclick();
    assert.equal(b.mediaRequests.length, 0);
    assert.match(b.elements['microphone-status'].textContent, /host|secure context|AudioWorklet/);
  }
});

test('explicit capture sends enable first and uses only a silent capture graph, independent of playback volume', async () => {
  const b = browser(), ws = await b.connect();
  await b.elements['enable-microphone'].onclick();
  assert.equal(b.mediaRequests.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(b.mediaRequests[0])), {
    audio: {echoCancellation: {ideal: true}, noiseSuppression: {ideal: true}, autoGainControl: {ideal: true}}, video: false
  });
  assert.match(b.elements['microphone-status'].textContent, /ACTIVE/);
  const context = b.contexts[0], node = b.workletNodes[0];
  const source = context.nodes.find(n => n.kind === 'microphone');
  assert.deepEqual(source.connections, [node]);
  assert.equal(node.connections.length, 1);
  const silentGain = node.connections[0];
  assert.equal(silentGain.kind, 'gain'); assert.equal(silentGain.gain.value, 0);
  assert.deepEqual(silentGain.connections, [context.destination]);
  assert.equal(node.configuration.channelCount, 1);
  assert.equal(source.connections.includes(context.destination), false);
  assert.deepEqual(controls(ws).at(-1), {type: 'microphone', enabled: true, id: 1});
  node.port.onmessage(packet(context));
  assert.equal(binary(ws).length, 1);
  assert.equal(typeof ws.sent[1], 'string'); assert.ok(ws.sent[2] instanceof ArrayBuffer);
  b.elements.volume.value = '250'; b.elements.volume.oninput();
  assert.equal(context.nodes.find(n => n.kind === 'gain').gain.value, 2.5);
  assert.equal(silentGain.gain.value, 0, 'listening volume cannot unmute the microphone graph');
  assert.equal(b.elements['volume-value'].textContent, '250%');
});

test('backpressure and stale worklet packets are dropped, not queued for later or after mute', async () => {
  const b = browser(), ws = await b.connect(); await b.elements['enable-microphone'].onclick();
  const node = b.workletNodes[0], handler = node.port.onmessage, context = b.contexts[0];
  ws.bufferedAmount = 17280; handler(packet(context)); assert.equal(binary(ws).length, 1);
  ws.bufferedAmount = 17281; handler(packet(context)); assert.equal(binary(ws).length, 1);
  ws.bufferedAmount = 0; context.currentTime = 1;
  handler(packet(context, .74)); assert.equal(binary(ws).length, 1);
  handler(packet(context)); assert.equal(binary(ws).length, 2);
  handler({data: {type: 'packet', pcm: new ArrayBuffer(4), capturedAt: 1}});
  assert.equal(binary(ws).length, 2);
  b.elements['mute-microphone'].onclick(); handler(packet(context));
  assert.equal(binary(ws).length, 2);
  assert.equal(b.streams[0].track.stops, 1);
  assert.equal(node.port.closed, true); assert.equal(node.disconnects, 1);
  assert.equal(b.urls.size, 0); assert.equal(b.revoked.length, 1);
  assert.deepEqual(controls(ws).at(-1), {type: 'microphone', enabled: false, id: 2});
  assert.equal(b.elements['enable-microphone'].disabled, false);
  await b.elements['enable-microphone'].onclick();
  handler(packet(context)); assert.equal(binary(ws).length, 2, 'old mic generation cannot send in the new activation');
  b.workletNodes[1].port.onmessage(packet(context)); assert.equal(binary(ws).length, 3);
  assert.equal(b.streams.length, 2, 'unmute requests a fresh microphone stream');
  assert.equal(context.modules.length, 1, 'processor registration is reused within an AudioContext');
  assert.equal(b.revoked.length, 1);
});

test('permission rejection leaves playback connected and capture off', async () => {
  const b = browser({getUserMedia: () => Promise.reject(new Error('Permission denied'))});
  const ws = await b.connect(); await b.elements['enable-microphone'].onclick();
  assert.match(b.elements['microphone-status'].textContent, /Permission denied/);
  assert.equal(b.elements['enable-microphone'].disabled, false);
  assert.equal(ws.readyState, 1); assert.equal(b.workletNodes.length, 0);
  assert.equal(controls(ws).length, 1);
});

test('optional microphone acknowledgements do not invalidate ready or reactivate a muted mic', async () => {
  const b = browser(), ws = await b.connect(); await b.elements['enable-microphone'].onclick();
  ws.message({type: 'microphone_ack', enabled: true});
  ws.message(new ArrayBuffer(1920));
  assert.equal(ws.readyState, 1); assert.match(b.elements['microphone-status'].textContent, /ACTIVE/);
  ws.message({type: 'microphone_ack', enabled: false});
  assert.equal(b.streams[0].track.stops, 1);
  assert.match(b.elements['microphone-status'].textContent, /host confirmed/);
  ws.message({type: 'microphone_ack', enabled: true});
  assert.doesNotMatch(b.elements['microphone-status'].textContent, /ACTIVE/);
  ws.message(new ArrayBuffer(1920)); assert.equal(ws.readyState, 1);
});

test('delayed mute acknowledgement cannot stop a newer microphone generation', async () => {
  const b = browser(), ws = await b.connect();
  await b.elements['enable-microphone'].onclick();
  b.elements['mute-microphone'].onclick();
  const mutedId = controls(ws).at(-1).id;
  await b.elements['enable-microphone'].onclick();
  const newId = controls(ws).at(-1).id;
  assert.notEqual(newId, mutedId);
  ws.message({type: 'microphone_ack', enabled: false, id: mutedId});
  assert.match(b.elements['microphone-status'].textContent, /ACTIVE/);
  assert.equal(b.streams[1].track.stops, 0);
  ws.message({type: 'microphone_ack', enabled: true, id: newId});
  assert.match(b.elements['microphone-status'].textContent, /ACTIVE/);
});

test('disconnect while getUserMedia is pending stops its late stream without disturbing a new session', async () => {
  const pending = deferred(), fresh = stream(); let calls = 0;
  const b = browser({getUserMedia: () => ++calls === 1 ? pending.promise : Promise.resolve(fresh)});
  const oldWs = await b.connect();
  const oldRequest = b.elements['enable-microphone'].onclick();
  assert.match(b.elements['microphone-status'].textContent, /pending/);
  const oldMessage = oldWs.onmessage, oldClose = oldWs.onclose, oldError = oldWs.onerror;
  b.elements.disconnect.onclick(); assert.equal(b.contexts[0].closed, 1);
  const newWs = await b.connect(); await b.elements['enable-microphone'].onclick();
  const late = stream(); pending.resolve(late); await oldRequest;
  assert.equal(late.track.stops, 1); assert.equal(fresh.track.stops, 0);
  assert.equal(b.workletNodes.length, 1);
  oldMessage({data: JSON.stringify({type: 'error', message: 'old error'})}); oldClose(); oldError();
  assert.equal(newWs.readyState, 1); assert.match(b.elements['microphone-status'].textContent, /ACTIVE/);
  assert.equal(binary(oldWs).length, 0);
});

test('cancel permission request and retry does not let the first request enable capture', async () => {
  const pending = deferred(), fresh = stream(); let calls = 0;
  const b = browser({getUserMedia: () => ++calls === 1 ? pending.promise : Promise.resolve(fresh)});
  const ws = await b.connect(), first = b.elements['enable-microphone'].onclick();
  assert.equal(b.elements['mute-microphone'].textContent, 'Cancel microphone request');
  b.elements['mute-microphone'].onclick(); await b.elements['enable-microphone'].onclick();
  const old = stream(); pending.resolve(old); await first;
  assert.equal(old.track.stops, 1); assert.equal(fresh.track.stops, 0);
  assert.equal(controls(ws).filter(message => message.enabled === true).length, 1);
});

test('late getUserMedia rejection after disconnect cannot replace a newer status', async () => {
  const pending = deferred(), b = browser({getUserMedia: () => pending.promise});
  await b.connect(); const request = b.elements['enable-microphone'].onclick();
  b.elements.disconnect.onclick(); await b.connect(false);
  const status = b.elements['microphone-status'].textContent;
  pending.reject(new Error('late permission denial')); await request;
  assert.equal(b.elements['microphone-status'].textContent, status);
  assert.equal(b.sockets[1].readyState, 1);
});

for (const outcome of ['resolve', 'reject']) {
  test(`pending AudioContext.resume ${outcome} cannot resurrect or disconnect an old connection`, async () => {
    const pending = deferred(); let calls = 0;
    const b = browser({resume: () => ++calls === 1 ? pending.promise : Promise.resolve()});
    b.elements.consent.checked = true;
    const first = b.elements.connect.onclick();
    b.elements.disconnect.onclick();
    assert.equal(b.contexts[0].closed, 1);
    await b.connect();
    if (outcome === 'resolve') pending.resolve(); else pending.reject(new Error('old resume failed'));
    await first;
    assert.equal(b.sockets.length, 1); assert.equal(b.sockets[0].readyState, 1);
    assert.equal(b.contexts[1].closed, 0);
  });
  test(`disconnect during worklet loading cleans tracks and Blob even on late ${outcome}`, async () => {
    const pending = deferred(), b = browser({addModule: () => pending.promise});
    await b.connect(); const request = b.elements['enable-microphone'].onclick(); await settle();
    assert.equal(b.urls.size, 1);
    b.elements.disconnect.onclick();
    assert.equal(b.streams[0].track.stops, 1); assert.equal(b.urls.size, 0);
    if (outcome === 'resolve') pending.resolve(); else pending.reject(new Error('module cancelled'));
    await request;
    assert.equal(b.workletNodes.length, 0); assert.equal(b.revoked.length, 1);
    assert.equal(b.elements.connect.disabled, false);
  });
}

test('cancel during microphone context resume cleans the loaded module and never activates', async () => {
  const pending = deferred(); let calls = 0;
  const b = browser({resume: () => ++calls === 1 ? Promise.resolve() : pending.promise});
  const ws = await b.connect(), request = b.elements['enable-microphone'].onclick(); await settle();
  b.elements['mute-microphone'].onclick(); pending.resolve(); await request;
  assert.equal(b.streams[0].track.stops, 1); assert.equal(b.workletNodes.length, 0);
  assert.equal(b.urls.size, 0); assert.equal(controls(ws).length, 1);
});

for (const reason of ['disconnect', 'socket error', 'socket close', 'pagehide', 'host error', 'consent', 'timeout']) {
  test(`${reason} closes playback, microphone, context, worklet, timer and Blob resources`, async () => {
    const b = browser(), ws = await b.connect(); await b.elements['enable-microphone'].onclick();
    ws.message(new ArrayBuffer(1920));
    const context = b.contexts[0], handler = b.workletNodes[0].port.onmessage;
    if (reason === 'disconnect') b.elements.disconnect.onclick();
    if (reason === 'socket error') ws.error();
    if (reason === 'socket close') ws.remoteClose();
    if (reason === 'pagehide') b.listeners.pagehide();
    if (reason === 'host error') ws.message({type: 'error', message: 'Engineer microphone permission revoked.'});
    if (reason === 'consent') { b.elements.consent.checked = false; b.elements.consent.onchange(); }
    if (reason === 'timeout') b.advance(5001);
    assert.equal(context.closed, 1); assert.equal(b.streams[0].track.stops, 1);
    assert.equal(b.workletNodes[0].port.closed, true); assert.equal(ws.readyState, 3);
    assert.equal(b.timers.size, 0); assert.equal(b.urls.size, 0); assert.equal(b.revoked.length, 1);
    for (const node of context.nodes) assert.ok(node.disconnects > 0, `${node.kind} disconnected`);
    assert.equal(context.nodes.find(n => n.kind === 'playback').stops, 1);
    const sentCount = ws.sent.length; handler(packet(context)); assert.equal(ws.sent.length, sentCount);
    assert.equal(b.elements['enable-microphone'].disabled, true);
    assert.match(b.elements['microphone-status'].textContent, /off/);
    if (reason === 'host error') assert.match(b.elements.status.textContent, /permission revoked/);
  });
}

test('capture device ending immediately mutes and tells the host', async () => {
  const b = browser(), ws = await b.connect(); await b.elements['enable-microphone'].onclick();
  b.streams[0].track.end();
  assert.deepEqual(controls(ws).at(-1), {type: 'microphone', enabled: false, id: 2});
  assert.match(b.elements['microphone-status'].textContent, /device stopped/);
  assert.equal(b.urls.size, 0);
});

test('bounded jitter playback discards burst backlog and decodes signed PCM correctly', async () => {
  const b = browser(), ws = await b.connect(), frame = new ArrayBuffer(1920);
  new DataView(frame).setInt16(0, -32768, true);
  for (let i = 0; i < 40; i++) ws.message(frame);
  const sources = b.contexts[0].nodes.filter(node => node.kind === 'playback');
  assert.equal(sources[0].buffer.getChannelData(0)[0], -1);
  assert.ok(sources.some(source => source.stops > 0));
  assert.ok(sources.filter(source => source.stops === 0).length <= 11);
  assert.ok(sources.every(source => source.startTime <= .27));
  assert.equal(b.mediaRequests.length, 0);
});

test('invalid format, role, permission flag and binary before ready fail closed', async () => {
  const ready = {type: 'ready', sample_rate: 48000, block_size: 960, encoding: 'pcm_s16le', role: 'engineer', engineer_microphone_allowed: true};
  for (const invalid of [{...ready, role: 'listener'}, {...ready, block_size: 480}, {...ready, sample_rate: 44100},
    {...ready, encoding: 'float32'}, {...ready, engineer_microphone_allowed: 'true'}, new ArrayBuffer(1920), 'not json']) {
    const b = browser(); b.elements.consent.checked = true; await b.elements.connect.onclick();
    b.sockets[0].open(); b.sockets[0].message(invalid);
    assert.equal(b.sockets[0].readyState, 3); assert.equal(b.contexts[0].closed, 1);
    assert.equal(b.mediaRequests.length, 0);
  }
  const b = browser(), ws = await b.connect(); await b.elements['enable-microphone'].onclick();
  ws.message(new ArrayBuffer(1918));
  assert.equal(b.streams[0].track.stops, 1); assert.equal(ws.readyState, 3);
});

test('cancel and re-enable during module loading shares registration without old-generation activation', async () => {
  const loading = deferred(), b = browser({addModule: () => loading.promise});
  const ws = await b.connect();
  const first = b.elements['enable-microphone'].onclick(); await settle();
  b.elements['mute-microphone'].onclick();
  const second = b.elements['enable-microphone'].onclick(); await settle();
  assert.equal(b.contexts[0].modules.length, 1);
  loading.resolve(); await Promise.all([first, second]);
  assert.equal(b.workletNodes.length, 1);
  assert.equal(b.streams[0].track.stops, 1); assert.equal(b.streams[1].track.stops, 0);
  assert.equal(controls(ws).filter(message => message.enabled === true).length, 1);
  assert.match(b.elements['microphone-status'].textContent, /ACTIVE/);
  assert.equal(b.urls.size, 0);
});

test('failed module registration cleans capture and can be retried', async () => {
  let loads = 0;
  const b = browser({addModule: () => ++loads === 1 ? Promise.reject(new Error('CSP denied worklet')) : Promise.resolve()});
  await b.connect(); await b.elements['enable-microphone'].onclick();
  assert.equal(b.streams[0].track.stops, 1); assert.equal(b.urls.size, 0);
  assert.match(b.elements['microphone-status'].textContent, /CSP denied worklet/);
  await b.elements['enable-microphone'].onclick();
  assert.equal(loads, 2); assert.equal(b.workletNodes.length, 1);
  assert.match(b.elements['microphone-status'].textContent, /ACTIVE/);
});

test('closed socket drops worklet packets even before its close event arrives', async () => {
  const b = browser(), ws = await b.connect(); await b.elements['enable-microphone'].onclick();
  ws.readyState = 3;
  b.workletNodes[0].port.onmessage(packet(b.contexts[0]));
  assert.equal(binary(ws).length, 0);
  ws.remoteClose(); assert.equal(b.streams[0].track.stops, 1);
});

test('binary send errors disconnect all resources', async () => {
  const b = browser(), ws = await b.connect(); await b.elements['enable-microphone'].onclick();
  ws.send = () => { throw new Error('transport failed'); };
  b.workletNodes[0].port.onmessage(packet(b.contexts[0]));
  assert.equal(b.streams[0].track.stops, 1); assert.equal(b.contexts[0].closed, 1);
  assert.equal(ws.readyState, 3); assert.equal(b.urls.size, 0);
});

test('microphone enable send failure cleans resources without emitting binary', async () => {
  const b = browser(), ws = await b.connect();
  ws.send = () => { throw new Error('send failed'); };
  await b.elements['enable-microphone'].onclick();
  assert.equal(b.streams[0].track.stops, 1); assert.equal(b.urls.size, 0);
  assert.equal(b.workletNodes[0].disconnects, 1); assert.equal(binary(ws).length, 0);
  assert.match(b.elements.status.textContent, /send failed/);
  assert.equal(b.contexts[0].closed, 1);
});
