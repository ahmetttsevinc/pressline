const stages = [...document.querySelectorAll(".stage")];
const motion = matchMedia("(prefers-reduced-motion: reduce)");
const options = {
  stations: 36,
  tilt: 0.42,
  parallax: 0.045,
  easing: 0.14,
  steel: "#c4d2e5",
  cobalt: "#095afe",
  ink: "#253452",
  light: "#f8fbff",
};
const canvas = document.createElement("canvas");
const gl =
  !motion.matches &&
  canvas.getContext("webgl2", { alpha: true, antialias: true });
if (gl)
  import("./turret.js")
    .then(({ createPress }) => mount(createPress(canvas, gl, options)))
    .catch(() => canvas.remove());

function mount(model) {
  const tools = document.querySelector(".tools"),
    turn = document.querySelector("#turn"),
    explode = document.querySelector("#explode");
  let heroAngle = 0,
    angle = 0,
    target = 0,
    open = 0,
    expanded = false,
    pitch = 0,
    tilt = 0,
    drag = null,
    frame = 0,
    lastFrame = 0,
    stage,
    visible = false;
  const note = document.querySelector(".station-note");
  const articles = [...document.querySelectorAll(".chapters article")];
  function wake() {
    if (!frame && visible && !document.hidden && !motion.matches)
      frame = requestAnimationFrame(draw);
  }
  function layout() {
    const hero = stages[0].getBoundingClientRect();
    const next = hero.bottom > 0 ? stages[0] : stages[1];
    const rect = next.getBoundingClientRect();
    visible = rect.top < innerHeight && rect.bottom > 0;
    if (next !== stage) {
      stage = next;
      stage.append(canvas);
      canvas.tabIndex = 0;
      canvas.setAttribute(
        "aria-label",
        "Rotate press with left and right arrow keys",
      );
    }
    if (stage === stages[1]) {
      const step = articles[1].getBoundingClientRect();
      const progress = Math.max(
        -1,
        Math.min(
          1,
          (step.top +
            step.height / 2 -
            (innerHeight + (innerWidth <= 740 ? rect.height : 0)) / 2) /
            step.height,
        ),
      );
      target = progress * 0.92;
      expanded = Math.max(0, Math.min(1, progress * 1.7 - 0.28));
      note.hidden = Math.abs(progress) >= 0.45 || motion.matches || gl.isContextLost();
      model.inspect(!note.hidden);
    } else {
      note.hidden = true;
      target = heroAngle;
      expanded = explode.getAttribute("aria-pressed") === "true";
      model.inspect(false);
    }
    tools.hidden = motion.matches || gl.isContextLost();
    canvas.hidden = tools.hidden;
    wake();
  }
  function draw(time) {
    frame = 0;
    if (!visible || document.hidden || motion.matches || gl.isContextLost())
      return;
    // Time-based damping keeps touch and scroll transitions consistent at different refresh rates.
    const frames = lastFrame ? Math.min(6, (time - lastFrame) * 0.06) : 1;
    const blend = 1 - (1 - options.easing) ** frames;
    lastFrame = time;
    angle += (target - angle) * blend;
    open += (Number(expanded) - open) * blend;
    tilt += (pitch - tilt) * blend;
    model.render(angle, open, tilt);
    if (
      Math.abs(target - angle) +
        Math.abs(open - Number(expanded)) +
        Math.abs(pitch - tilt) >
      0.0005
    )
      wake();
    else lastFrame = 0;
  }
  function rotate(delta) {
    target += delta;
    if (stage === stages[0]) heroAngle = target;
    wake();
  }
  turn.onclick = () => rotate(Math.PI / 4);
  explode.onclick = () => {
    explode.setAttribute("aria-pressed", String(!expanded));
    layout();
  };
  turn.onkeydown = canvas.onkeydown = (e) => {
    if (["ArrowRight", "ArrowLeft"].includes(e.key)) {
      e.preventDefault();
      rotate(e.key === "ArrowRight" ? 0.24 : -0.24);
    }
  };
  canvas.onpointerdown = (e) => {
    canvas.setPointerCapture(e.pointerId);
    drag = e.clientX;
  };
  canvas.onlostpointercapture = () => (drag = null);
  canvas.onpointermove = (e) => {
    if (drag !== null) {
      rotate((e.clientX - drag) * 0.009);
      drag = e.clientX;
    } else if (e.pointerType === "mouse") {
      pitch = (e.offsetY / canvas.clientHeight - 0.5) * 2 * options.parallax;
      wake();
    }
  };
  canvas.onpointerleave = () => {
    pitch = 0;
    wake();
  };
  function resize() {
    model.size(stages[0].clientWidth, stages[0].clientHeight);
    layout();
  }
  canvas.addEventListener("webglcontextlost", (e) => {
    e.preventDefault();
    layout();
  });
  canvas.addEventListener("webglcontextrestored", layout);
  window.addEventListener("scroll", layout, { passive: true });
  window.addEventListener("resize", resize);
  motion.addEventListener("change", layout);
  document.addEventListener("visibilitychange", layout);
  window.addEventListener("pagehide", (e) => {
    if (e.persisted) return;
    cancelAnimationFrame(frame);
    window.removeEventListener("resize", resize);
    window.removeEventListener("scroll", layout);
    motion.removeEventListener("change", layout);
    document.removeEventListener("visibilitychange", layout);
    model.dispose();
  });
  resize();
}
