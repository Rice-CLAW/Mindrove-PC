"use strict";

(() => {
  const byId = id => document.getElementById(id);
  const canvas = byId("game-canvas");
  const pen = canvas.getContext("2d");
  const width = canvas.width;
  const movementSpeed = 325;
  const height = canvas.height;
  const gameChoice = byId("game-kind");
  const controlChoice = byId("game-controls");
  const verticalChoice = byId("game-vertical");
  const start = byId("game-start");
  const pause = byId("game-pause");
  const clear = byId("game-neutral");
  const keys = new Set();
  const arrowKeys = ["ArrowUp", "ArrowDown"];
  const paint = {background: "#091321", grid: "#172b42", player: "#75f5ce", warning: "#ff9a9b", gold: "#ffd387", muted: "#53748a", white: "#eef5ff"};
  const menu = {
    rally: {title: "Wall Rally", description: "Return the ball to the target wall. Hit the moving target for bonus points."},
    beacons: {title: "Beacon Run", description: "Slide up and down the rail to collect as many beacons as you can in 40 seconds."},
    drift: {title: "Drift Field", description: "Move up and down to dodge incoming hazards. Your score is your survival time."},
  };

  let match;
  let phase = "idle";
  let previous = performance.now();
  let arm = {ready: false, y: 0, available: {}, online: false};
  let armUpdated = 0;
  let pending = false;
  let generation = 0;
  let stopping = Promise.resolve();

  const clamp = (x, low, high) => Math.max(low, Math.min(x, high));
  const random = (low, high) => low + (high - low) * Math.random();
  const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
  const usingArm = () => controlChoice.value === "armband";
  const hasCalibration = () => arm.available[verticalChoice.value];
  const armReady = () => arm.ready && arm.vertical === verticalChoice.value && performance.now() - armUpdated < 500;

  function text(id, value) {
    const node = byId(id);
    if (node.textContent !== value) node.textContent = value;
  }

  function message(value) {
    byId("game-error").hidden = !value;
    text("game-error", value);
  }

  function overlay(title, note) {
    byId("game-overlay").hidden = !title;
    text("game-overlay-title", title);
    text("game-overlay-note", note);
    text("game-announcement", title ? `${title}. ${note}` : "Game running.");
  }

  function renderControls() {
    const info = menu[gameChoice.value];
    text("game-description", info.description);
    byId("game-vertical-field").hidden = !usingArm();
    byId("game-stick").hidden = !usingArm();
    clear.hidden = !usingArm();
    const needCalibration = usingArm() && arm.online && !hasCalibration();
    const requested = needCalibration ? [verticalChoice.value] : [];
    const links = byId("game-calibrations");
    links.hidden = requested.length === 0;
    if (links.dataset.testList !== requested.join(",")) {
      links.dataset.testList = requested.join(",");
      const names = {tilt: "Forearm tilt", vertical: "Vertical motion", elevation: "Forearm elevation", wrist: "Wrist flexion / extension / rest", rotation: "Forearm rotation"};
      links.replaceChildren(...requested.map(test => {
        const link = document.createElement("a");
        link.href = "#motion-title";
        link.textContent = `Calibrate ${names[test]}`;
        link.addEventListener("click", () => {
          const select = byId("motion-test");
          if (!select.disabled && select.value !== test) {
            select.value = test;
            select.dispatchEvent(new Event("change"));
          }
        });
        return link;
      }));
    }
    if (!usingArm()) {
      text("game-setup", "Focus the game and use the up/down arrow keys.");
    } else if (!arm.online) {
      text("game-setup", "Connect your armband to use motion controls.");
    } else if (needCalibration) {
      text("game-setup", "Calibrate the required movements and any enabled EMG gates before playing.");
    } else {
      const instructions = {
        tilt: "Tilt up or down.",
        vertical: "Make a short lift or drop to move up or down. Diagonal gestures count. Pause briefly between gestures.",
        elevation: "Raise or lower the hand end of your forearm. Pause briefly at the new angle between gestures.",
        rotation: "Roll left to go up and right to go down.",
        wrist: "Extend to go up and flex to go down.",
      };
      const behavior = verticalChoice.value === "wrist"
        ? " Relax to stop."
        : " The last detected direction controls movement. Use Clear direction to stop.";
      text("game-setup", instructions[verticalChoice.value] + behavior
        + " With EMG gating, relax before activating a new direction.");
    }
    start.disabled = pending || (usingArm() && (!arm.online || !hasCalibration()));
    start.textContent = phase === "idle" ? "Start" : "Restart";
    pause.disabled = pending || (phase !== "running" && phase !== "paused");
    pause.textContent = phase === "paused" ? "Resume" : "Pause";
    clear.disabled = pending || !arm.online || !hasCalibration();
  }

  function freshMatch() {
    match = {
      kind: gameChoice.value, x: gameChoice.value === "drift" ? 128 : width / 2, y: height / 2, score: 0, elapsed: 0,
      lives: 3, serve: 0.65, ball: {x: 330, y: 180, vx: -310, vy: 100},
      beacons: [], hazards: [], spawn: 0.6,
    };
    match.beacons = [newBeacon()];
    updateHud();
  }

  function newBeacon() {
    const below = match.y + 70 <= height - 36;
    const above = match.y - 70 >= 36;
    const goBelow = below && (!above || Math.random() < .5);
    const y = goBelow ? random(match.y + 70, height - 36) : random(36, match.y - 70);
    return {x: match.x, y};
  }

  function updateHud() {
    text("game-score", match.kind === "drift" ? `${match.score}s survived` : `Score ${match.score}`);
    text("game-meter", match.kind === "rally" ? `${match.lives} ${match.lives === 1 ? "life" : "lives"}`
      : match.kind === "beacons" ? `${Math.max(0, Math.ceil(40 - match.elapsed))}s left` : "Avoid hazards");
    if (usingArm()) {
      const y = armReady() ? arm.y : 0;
      text("game-stick", y < 0 ? "Moving up" : y > 0 ? "Moving down" : "Stopped");
    }
  }

  function finish(title) {
    phase = "ended";
    const score = match.kind === "drift" ? `${match.score} seconds survived` : `${match.score} points`;
    overlay(title, score);
    releaseArm();
    renderControls();
  }

  function rally(input, dt) {
    const x = 43;
    match.y = clamp(match.y + input.y * movementSpeed * dt, 41, height - 41);
    if (match.serve > 0) {
      match.serve -= dt;
      return;
    }
    const ball = match.ball;
    const previousX = ball.x;
    ball.x += ball.vx * dt;
    ball.y += ball.vy * dt;
    if (ball.y < 9 || ball.y > height - 9) {
      ball.y = clamp(ball.y, 9, height - 9);
      ball.vy *= -1;
    }
    if (ball.x > width - 25) {
      if (Math.abs(ball.y - targetHeight()) < 38) match.score += 3;
      ball.x = width - 25;
      ball.vx = -Math.abs(ball.vx);
    }
    if (ball.vx < 0 && previousX >= x + 12 && ball.x <= x + 12 && Math.abs(ball.y - match.y) < 48) {
      ball.x = x + 12;
      ball.vx = Math.min(720, -ball.vx + 13);
      ball.vy = clamp(6 * (ball.y - match.y) + input.y * 45, -310, 310);
      match.score++;
    }
    if (ball.x < -12) {
      match.lives--;
      if (!match.lives) {
        finish("Rally over");
        return;
      }
      match.serve = .7;
      match.ball = {x: 330, y: random(85, height - 85), vx: -310, vy: random(-150, 150)};
    }
  }

  function targetHeight() {
    return height * .5 + Math.sin(match.elapsed * 1.05) * 98;
  }

  function addHazard() {
    const x = width + 24;
    const y = clamp(match.y + random(-75, 75), 20, height - 20);
    const speed = random(155, 230) + Math.min(110, match.elapsed * 2.8);
    match.hazards.push({x, y, vx: -speed, radius: random(10, 19)});
  }

  function field(input, dt) {
    match.y = clamp(match.y + input.y * movementSpeed * dt, 16, height - 16);
    if (match.kind === "beacons") {
      if (distance(match, match.beacons[0]) < 27) {
        match.score++;
        match.beacons[0] = newBeacon();
      }
      if (match.elapsed >= 40) finish("Time’s up");
      return;
    }
    match.score = Math.floor(match.elapsed);
    match.spawn -= dt;
    if (match.spawn <= 0) {
      addHazard();
      match.spawn = Math.max(.18, .8 - match.elapsed * .018);
    }
    for (const hazard of match.hazards) {
      hazard.x += hazard.vx * dt;
      if (distance(match, hazard) < hazard.radius + 12) {
        finish("Collision");
        return;
      }
    }
    match.hazards = match.hazards.filter(h => h.x > -45);
  }

  function disk(x, y, radius, fill, stroke) {
    pen.beginPath();
    pen.arc(x, y, radius, 0, Math.PI * 2);
    if (fill) {
      pen.fillStyle = fill;
      pen.fill();
    }
    if (stroke) {
      pen.strokeStyle = stroke;
      pen.stroke();
    }
  }

  function draw() {
    pen.fillStyle = paint.background;
    pen.fillRect(0, 0, width, height);
    pen.strokeStyle = paint.grid;
    pen.lineWidth = 1;
    pen.beginPath();
    for (let x = 0; x < width; x += 30) { pen.moveTo(x + .5, 0); pen.lineTo(x + .5, height); }
    for (let y = 0; y < height; y += 30) { pen.moveTo(0, y + .5); pen.lineTo(width, y + .5); }
    pen.stroke();

    if (match.kind === "rally") {
      pen.fillStyle = paint.muted;
      pen.fillRect(width - 17, 10, 3, height - 20);
      pen.fillStyle = paint.gold;
      pen.fillRect(width - 17, targetHeight() - 38, 6, 76);
      pen.fillStyle = paint.player;
      pen.fillRect(35, match.y - 40, 12, 80);
      disk(match.ball.x, match.ball.y, 7, paint.white);
      if (match.serve > 0) disk(match.ball.x, match.ball.y, 15 + match.serve * 20, null, paint.muted);
    } else {
      pen.strokeStyle = paint.muted;
      pen.setLineDash([5, 7]);
      pen.beginPath();
      pen.moveTo(match.x, 0);
      pen.lineTo(match.x, height);
      pen.stroke();
      pen.setLineDash([]);
      for (const beacon of match.kind === "beacons" ? match.beacons : []) {
        const pulse = 14 + 5 * Math.sin(match.elapsed * 5);
        disk(beacon.x, beacon.y, pulse, null, paint.gold);
        disk(beacon.x, beacon.y, 7, paint.gold);
      }
      for (const h of match.hazards) {
        pen.strokeStyle = paint.warning;
        pen.beginPath();
        pen.moveTo(h.x, h.y);
        pen.lineTo(h.x - h.vx * .13, h.y);
        pen.stroke();
        disk(h.x, h.y, h.radius, "#512b43", paint.warning);
      }
      const {x, y} = match;
      disk(x, y, 19, null, paint.muted);
      pen.fillStyle = paint.player;
      pen.beginPath();
      pen.moveTo(x, y - 12);
      pen.lineTo(x + 12, y);
      pen.lineTo(x, y + 12);
      pen.lineTo(x - 12, y);
      pen.closePath();
      pen.fill();
    }
  }

  function releaseArm() {
    generation++;
    if (usingArm()) stopArm();
  }

  function stopArm() {
    stopping = stopping.then(() => request("/api/game/stop", {})).catch(() => {});
  }

  function reset() {
    releaseArm();
    phase = "idle";
    keys.clear();
    freshMatch();
    message("");
    overlay(menu[gameChoice.value].title, "Press Start to play.");
    draw();
    renderControls();
  }

  async function clearDirection() {
    await stopping;
    await request("/api/game/neutral", {vertical: verticalChoice.value});
    arm = await request("/api/game/input");
    armUpdated = performance.now();
  }

  async function begin() {
    if (pending) return;
    pending = true;
    message("");
    renderControls();
    const version = ++generation;
    try {
      if (usingArm()) await clearDirection();
      if (version !== generation) return;
      freshMatch();
      phase = "running";
      previous = performance.now();
      overlay("", "");
      canvas.focus({preventScroll: true});
    } catch (error) {
      message(error.message);
    } finally {
      pending = false;
      renderControls();
    }
  }

  async function pollArm() {
    if (usingArm() && !pending) {
      const version = generation;
      try {
        const current = await request("/api/game/input");
        if (version === generation && usingArm()) {
          arm = current;
          armUpdated = performance.now();
        }
      } catch {
        if (version === generation) arm = {ready: false, y: 0, available: {}, online: false};
      }
      renderControls();
      updateHud();
    }
    setTimeout(pollArm, usingArm() && (phase === "running" || pending) ? 50 : 420);
  }

  function frame(now) {
    const dt = clamp((now - previous) / 1000, 0, .03);
    previous = now;
    if (phase === "running") {
      if (usingArm() && !armReady()) {
        phase = "paused";
        overlay("Controls paused", "Clear the direction and resume when the armband is ready.");
        renderControls();
      } else {
        const input = usingArm() ? arm : {
          y: Number(keys.has("ArrowDown")) - Number(keys.has("ArrowUp")),
        };
        match.elapsed += dt;
        if (match.kind === "rally") rally(input, dt);
        else field(input, dt);
        updateHud();
        draw();
      }
    }
    requestAnimationFrame(frame);
  }

  start.addEventListener("click", begin);
  pause.addEventListener("click", () => {
    if (phase === "running") {
      phase = "paused";
      keys.clear();
      overlay("Paused", "Resume when you’re ready.");
    } else if (!usingArm() || armReady()) {
      phase = "running";
      overlay("", "");
      canvas.focus({preventScroll: true});
    } else {
      message("Clear the direction before resuming.");
    }
    renderControls();
  });
  clear.addEventListener("click", async () => {
    pending = true;
    message("");
    renderControls();
    ++generation;
    try {
      await clearDirection();
      canvas.focus({preventScroll: true});
    } catch (error) {
      message(error.message);
    } finally {
      pending = false;
      renderControls();
    }
  });
  gameChoice.addEventListener("change", reset);
  verticalChoice.addEventListener("change", reset);
  controlChoice.addEventListener("change", () => {
    if (!usingArm()) stopArm();
    reset();
  });
  canvas.addEventListener("keydown", event => {
    if (!usingArm() && phase === "running" && arrowKeys.includes(event.key)) {
      event.preventDefault();
      keys.add(event.key);
    }
  });
  window.addEventListener("keyup", event => keys.delete(event.key));
  canvas.addEventListener("blur", () => keys.clear());
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && phase === "running") pause.click();
  });
  reset();
  pollArm();
  requestAnimationFrame(frame);
})();
