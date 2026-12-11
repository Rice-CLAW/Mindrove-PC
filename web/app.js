"use strict";

const get = id => document.getElementById(id);
const source = get("source");
const address = get("address");
const port = get("port");
const connect = get("connect");
const record = get("record");
const motionTest = get("motion-test");
const gateEnabled = get("emg-gate-enabled");
const gatePercent = get("emg-threshold-percent");
const session = get("session");
const statusBadge = get("status");
const chart = get("chart");
const context = chart.getContext("2d");
const colors = ["#79f4d7", "#60c9fe", "#abafff", "#e1a9ff", "#f8a9c1", "#ffc78b", "#f3e897", "#98eab5"];
const formatNumber = new Intl.NumberFormat();
let state = {state: "offline", preview: [], seconds: 0, samples: 0};
let busy = false;
let serviceOnline = false;
let commandError = "";
let pollVersion = 0;
let filesSignature;
let lastRefresh = 0;

for (const [index, color] of colors.entries()) {
  const label = document.createElement("span");
  label.textContent = `CH ${index + 1}`;
  label.style.color = color;
  get("labels").append(label);
}

function draw() {
  const {width, height} = chart.getBoundingClientRect();
  if (!width || !height) return;
  const scale = window.devicePixelRatio || 1;
  const physicalWidth = Math.round(width * scale);
  const physicalHeight = Math.round(height * scale);
  if (chart.width !== physicalWidth || chart.height !== physicalHeight) {
    chart.width = physicalWidth;
    chart.height = physicalHeight;
  }
  context.setTransform(scale, 0, 0, scale, 0, 0);
  context.clearRect(0, 0, width, height);
  context.lineWidth = 1;
  const lane = height / colors.length;
  context.strokeStyle = "#223046";
  context.beginPath();
  for (let index = 1; index < colors.length; index++) {
    context.moveTo(0, index * lane);
    context.lineTo(width, index * lane);
  }
  for (let index = 1; index < 8; index++) {
    context.moveTo(width * index / 8, 0);
    context.lineTo(width * index / 8, height);
  }
  context.stroke();

  const rows = state.preview;
  if (!rows.length) return;
  const step = width / Math.max(1, state.rate - 1);
  const offset = Math.max(0, state.rate - rows.length);
  colors.forEach((color, channel) => {
    const values = rows.map(row => row[channel]);
    const valid = values.filter(value => value !== null);
    if (!valid.length) return;
    const min = Math.min(...valid);
    const max = Math.max(...valid);
    const midpoint = (min + max) / 2;
    const range = Math.max(1, max - min);
    const center = (channel + 0.5) * lane;
    let drawing = false;
    context.strokeStyle = color;
    context.beginPath();
    values.forEach((value, index) => {
      if (value === null) {
        drawing = false;
        return;
      }
      const x = (offset + index) * step;
      const y = center - (value - midpoint) / range * lane * .75;
      if (drawing) context.lineTo(x, y);
      else context.moveTo(x, y);
      drawing = true;
    });
    context.stroke();
  });
}

function render() {
  const recording = Boolean(state.recording);
  const online = state.state === "online";
  const offline = state.state === "offline";
  if (!offline && state.mode) source.value = state.mode;
  source.disabled = !offline || busy;
  address.disabled = port.disabled = source.disabled;
  get("network").hidden = source.value !== "device";
  connect.disabled = busy || !serviceOnline || state.state === "disconnecting";
  connect.textContent = offline ? "Connect" : online ? "Disconnect" :
    state.state === "connecting" ? "Cancel connection" : "Disconnecting…";
  record.disabled = busy || !online || !serviceOnline || Boolean(state.motion?.calibration);
  record.classList.toggle("active", recording);
  record.querySelector("span").textContent = recording ? "Stop and save" : "Start recording";
  session.disabled = recording || busy;
  const totalSeconds = Math.floor(state.seconds);
  get("elapsed").textContent = [Math.floor(totalSeconds / 60), totalSeconds % 60]
    .map(number => String(number).padStart(2, "0")).join(":");
  get("count").textContent = formatNumber.format(state.samples);
  const badges = {
    offline: "Disconnected",
    connecting: "Connecting",
    online: state.mode === "demo" ? "Demo connected" : "Band connected",
    disconnecting: "Disconnecting",
  };
  const badgeText = serviceOnline ? (recording ? "Recording" : badges[state.state]) : "Server offline";
  statusBadge.dataset.state = serviceOnline ? (recording ? "recording" : state.state) : "offline";
  if (statusBadge.querySelector("b").textContent !== badgeText) {
    statusBadge.querySelector("b").textContent = badgeText;
  }
  get("rate").textContent = `8 CH · ${state.rate || 500} HZ${state.rate ? "" : " NOMINAL"}`;
  get("empty-signal").hidden = state.preview.length > 0;
  get("empty-signal").textContent = state.state === "connecting"
    ? "Waiting for the first samples…" : "Connect a source to see live signals.";
  const error = commandError || state.error;
  get("error").hidden = !error;
  if (get("error").textContent !== error) get("error").textContent = error;
  renderMotion(online && serviceOnline);
  draw();
}

function renderMotion(online) {
  const motion = online ? state.motion : null;
  const calibration = motion?.calibration;
  const calibrated = motion?.calibrated;
  const test = state.test || "anterior_dorsal";
  const wrist = test === "wrist";
  const vertical = test === "vertical";
  const elevation = test === "elevation";
  const gate = state.gate_enabled ?? (test === "anterior_dorsal");
  if (!busy) gateEnabled.checked = gate;
  gateEnabled.disabled = busy || !serviceOnline || Boolean(calibration);
  gatePercent.disabled = gateEnabled.disabled || !gate;
  if (!busy && document.activeElement !== gatePercent) gatePercent.value = state.threshold_percent ?? 100;
  if (!busy) motionTest.value = test;
  motionTest.disabled = busy || !serviceOnline || Boolean(state.recording || calibration)
    || state.state === "connecting" || state.state === "disconnecting";
  const descriptions = {
    anterior_dorsal: "Classify anterior and dorsal movement.",
    tilt: "Detect upward or downward tilting from your current forearm orientation.",
    elevation: "Detect raising or lowering the hand end of your forearm using gravity as a reference.",
    vertical: "Detect short lifts or drops relative to gravity. Diagonal movements count.",
    rotation: "Detect left or right twisting around the long axis of your forearm.",
    wrist: "Classify wrist flexion, extension, and rest from forearm EMG.",
  };
  get("test-description").textContent = descriptions[test];
  const calibrationButton = get("calibrate");
  calibrationButton.disabled = busy || !online || Boolean(state.recording);
  calibrationButton.textContent = calibration ? "Cancel calibration" : calibrated ? "Recalibrate" : "Start calibration";
  const emgCalibration = get("calibrate-emg");
  emgCalibration.hidden = !calibrated || !gate || Boolean(calibration);
  emgCalibration.disabled = busy || !online || Boolean(state.recording);
  emgCalibration.textContent = motion?.calibrated_threshold == null ? "Calibrate EMG gate" : "Recalibrate EMG gate";
  const gyro = motion?.source === "gyroscope";
  let badge = "UNCALIBRATED";
  if (calibration) badge = "CALIBRATING";
  else if (calibrated) {
    const sensors = {emg: "EMG", gyroscope: "GYROSCOPE", gravity_elevation: "IMU + GRAVITY"};
    badge = `CALIBRATED · ${sensors[motion.source] || "ACCELEROMETER"}`;
  }
  get("motion-status").textContent = badge;

  let guide = "Connect the band to calibrate.";
  let detail = "Calibrate after putting on or repositioning the armband.";
  if (online) {
    guide = calibrated ? "Try the test movements."
      : (vertical || elevation) ? "Hold still to start calibration."
      : "Support your forearm and relax to start.";
    if (calibrated) {
      detail = wrist ? "Hold each wrist position briefly. An uncertain reading means the EMG windows are ambiguous."
        : gate ? "Activate as you move. Pause briefly between movements."
        : "Pause briefly between movements. The name stays visible until your next detection.";
    } else {
      detail = wrist ? "Four repetitions of each class. Keep your forearm still and move at the wrist."
        : elevation ? "Start with your forearm roughly level. Lift and lower the hand end at the elbow and pause after each prompt."
        : vertical ? "Calibrate three lifts and three drops. Start from a comfortable pose and pause after each motion."
        : "Three repetitions per direction. Start each calibration movement from the same pose.";
    }
  }
  if (calibration) {
    const prompts = {
      emg_rest: ["Get ready to relax", "Stay still and relaxed", "Keep your forearm supported for the EMG baseline."],
      rest: ["Get ready to relax", "Stay still and relaxed", wrist && calibration.step > 1
        ? "Rest with your wrist relaxed. You can vary your supported forearm pose between rest trials."
        : "Keep your forearm supported."],
      activate: ["Get ready to contract", "Contract your forearm muscles", "Use the effort you will use during a command. Keep your forearm still."],
      anterior: ["Return to rest for anterior", "Move your forearm anteriorly now", "Make one deliberate movement in the intended anterior direction, then hold."],
      dorsal: ["Return to rest for dorsal", "Move your forearm dorsally now", "Make one deliberate movement in the intended dorsal direction, then hold."],
      up: ["Return to the starting pose for up", "Tilt your forearm up now", "Raise the hand end of your forearm at the elbow. Keep the wrist and forearm twist fixed."],
      down: ["Return to the starting pose for down", "Tilt your forearm down now", "Lower the hand end of your forearm at the elbow. Keep the wrist and forearm twist fixed."],
      left: ["Return to the starting pose for left", "Roll your forearm left now", "Twist around your forearm’s long axis. Keep your elbow and wrist angle steady."],
      right: ["Return to the starting pose for right", "Roll your forearm right now", "Twist the opposite way around your forearm’s long axis. Keep your elbow and wrist angle steady."],
      flexion: ["Get ready for wrist flexion", "Flex your wrist now", "Bend toward the palm side and hold a comfortable, active position."],
      extension: ["Get ready for wrist extension", "Extend your wrist now", "Bend toward the back of the hand and hold a comfortable, active position."],
    };
    if (vertical) {
      prompts.rest = ["Get ready to hold still", "Hold your forearm still", "Use a comfortable starting pose."];
      prompts.up = ["Return to a comfortable starting height", "Lift your forearm now", "Lift the band once and hold at the end. A diagonal path is fine."];
      prompts.down = ["Return to a comfortable starting height", "Lower your forearm now", "Lower the band once and hold at the end. A diagonal path is fine."];
    }
    if (elevation) {
      prompts.rest = ["Get your forearm roughly level", "Hold your forearm level and still", "This pose establishes the gravity reference."];
      prompts.up = ["Return your forearm to roughly level", "Raise your forearm now", "Raise the hand end at your elbow, then hold until the next countdown. Keep the forearm twist steady."];
      prompts.down = ["Return your forearm to roughly level", "Lower your forearm now", "Lower the hand end at your elbow, then hold until the next countdown. Keep the forearm twist steady."];
    }
    const [ready, go, instruction] = prompts[calibration.task];
    guide = calibration.ready ? ready : go;
    detail = calibration.ready ? "Get into your starting position and hold still." : instruction;
    get("calibration-step").textContent = `Step ${calibration.step} of ${calibration.steps} · ${calibration.remaining}s`;
    if (state.mode === "demo") detail = "Demo mode supplies the calibration movements automatically.";
  }
  get("calibration-step").hidden = !calibration;
  if (get("calibration-guide").textContent !== guide) get("calibration-guide").textContent = guide;
  get("calibration-detail").textContent = detail;
  const error = calibration?.notice || motion?.error || "";
  get("calibration-error").hidden = !error;
  if (get("calibration-error").textContent !== error) get("calibration-error").textContent = error;

  const display = (value, digits, units) => value == null ? "—" : `${value.toFixed(digits)} ${units}`;
  get("axis-reading").hidden = wrist;
  get("axis-label").textContent = vertical ? "Vertical acceleration" : elevation ? "Forearm elevation" : "Direction axis";
  get("accuracy-reading").hidden = !wrist;
  get("wrist-accuracy").textContent = motion?.accuracy == null ? "—" : `${Math.round(motion.accuracy * 100)}%`;
  get("motion-rms").textContent = display(motion?.rms, 1, "µV");
  get("motion-threshold").textContent = display(motion?.threshold, 1, "µV");
  let gateStatus = "Off";
  if (gate) {
    if (calibration) gateStatus = "Calibrating";
    else if (motion?.threshold == null) gateStatus = "Needs calibration";
    else gateStatus = motion.gate ? "Open" : "Closed";
  }
  get("motion-gate").textContent = gateStatus;
  get("axis-accel").textContent = display(motion?.projection, gyro || elevation ? 1 : 3, gyro ? "°/s" : elevation ? "°" : "g");
  get("motion-event-label").textContent = wrist ? "Current wrist class" : "Last detected motion";
  const event = wrist ? motion?.prediction : motion?.last_event;
  get("motion-event").textContent = event === "gated" ? "Below EMG threshold" : event ? event[0].toUpperCase() + event.slice(1) : "—";
  get("motion-event").parentElement.dataset.live = String(wrist ? Boolean(event && !["gated", "uncertain"].includes(event)) : Boolean(motion?.direction));
}

async function request(path, payload) {
  const options = {signal: AbortSignal.timeout(5000)};
  if (payload !== undefined) {
    options.method = "POST";
    options.headers = {"Content-Type": "application/json", "X-Recorder-Request": "1"};
    options.body = JSON.stringify(payload);
  }
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "The recorder request failed.");
  return result;
}

async function refreshFiles() {
  const files = await request("/api/files");
  const signature = JSON.stringify(files);
  if (signature === filesSignature) return;
  filesSignature = signature;
  get("file-count").textContent = `${files.length} ${files.length === 1 ? "file" : "files"}`;
  get("files-empty").hidden = files.length > 0;
  get("files").replaceChildren(...files.map(file => {
    const row = document.createElement("li");
    const details = document.createElement("span");
    const metadata = document.createElement("small");
    metadata.textContent = `${new Date(file.modified * 1000).toLocaleString()} · ${formatNumber.format(Math.ceil(file.bytes / 1024))} KB`;
    details.append(file.name, metadata);
    const download = document.createElement("a");
    download.href = `/recordings/${encodeURIComponent(file.name)}`;
    download.textContent = "Download CSV";
    download.setAttribute("aria-label", `Download ${file.name}`);
    row.append(details, download);
    return row;
  }));
}

async function refreshStatus() {
  const version = ++pollVersion;
  try {
    const incoming = await request("/api/status");
    if (version !== pollVersion) return;
    serviceOnline = true;
    if (state.recording && !incoming.recording) lastRefresh = 0;
    state = incoming;
    if (Date.now() - lastRefresh > 3000) {
      lastRefresh = Date.now();
      await refreshFiles();
    }
  } catch {
    if (version === pollVersion) serviceOnline = false;
  } finally {
    if (version === pollVersion) render();
  }
}

async function command(path, payload = {}) {
  busy = true;
  commandError = "";
  render();
  try {
    await request(path, payload);
    lastRefresh = 0;
    await refreshStatus();
  } catch (error) {
    commandError = error.message;
  } finally {
    busy = false;
    render();
  }
}

source.addEventListener("change", render);
connect.addEventListener("click", () => {
  if (state.state !== "offline") {
    command("/api/disconnect");
    return;
  }
  if (source.value === "device" && !port.reportValidity()) return;
  command("/api/connect", {mode: source.value, address: address.value.trim(), port: port.value});
});
record.addEventListener("click", () => {
  if (state.recording) command("/api/stop");
  else command("/api/start", {name: session.value});
});
motionTest.addEventListener("change", () => {
  command("/api/test", {test: motionTest.value});
});
gateEnabled.addEventListener("change", () => {
  const percent = Number(gatePercent.value);
  command("/api/gate", {
    enabled: gateEnabled.checked,
    percent: Number.isInteger(percent) && percent >= 1 && percent <= 300 ? percent : state.threshold_percent ?? 100,
  });
});
gatePercent.addEventListener("change", () => {
  if (!gatePercent.reportValidity()) return;
  command("/api/gate", {enabled: gateEnabled.checked, percent: Number(gatePercent.value)});
});
get("calibrate-emg").addEventListener("click", () => command("/api/calibrate/emg"));
get("calibrate").addEventListener("click", () => {
  command(state.motion?.calibration ? "/api/calibrate/cancel" : "/api/calibrate");
});
new ResizeObserver(draw).observe(chart);
render();

async function poll() {
  if (!busy) await refreshStatus();
  setTimeout(poll, 250);
}
poll();
