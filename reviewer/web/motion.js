// Project a twisted loop of shaded spheres over a field of tangent strokes.
const canvas = document.querySelector("#field");
const ctx = canvas.getContext("2d");
const control = document.querySelector("#motion");
const { sin, cos, PI } = Math;
let paused = matchMedia("(prefers-reduced-motion: reduce)").matches;
let visible = false, frame, last = 0, t = 0, x = .5, y = .5, tx = .5, ty = .5;

function draw() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  const ratio = Math.min(devicePixelRatio, 2);
  if (canvas.width !== Math.round(w * ratio) || canvas.height !== Math.round(h * ratio)) {
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  }
  ctx.clearRect(0, 0, w, h);
  const cx = w * (.5 + .18 * (x - .5)) + .035 * w * sin(t);
  const cy = h * (.5 + .18 * (y - .5));
  const scale = Math.min(h * .31, w * .24);
  ctx.strokeStyle = getComputedStyle(canvas).color;
  ctx.globalAlpha = .55;
  ctx.lineWidth = .75;
  ctx.beginPath();
  for (let i = 4; i < w; i += 10) {
    for (let j = 4; j < h; j += 10) {
      const dx = i - cx, dy = j - cy;
      const d = Math.hypot(dx, dy);
      if (d < 1.34 * scale) continue;
      const a = Math.atan2(dx, -dy) + .85 * sin(d / 94 - t + j / 135);
      const u = cos(a) * 4.6, v = sin(a) * 4.6;
      ctx.moveTo(i-u, j-v);
      ctx.lineTo(i+u, j+v);
    }
  }
  ctx.stroke();
  ctx.globalAlpha = 1;
  const loop = [];
  for (let n = 0; n < 400; n++) {
    const a = n * PI / 200;
    const b = 3*a + t;
    const r = .76 + .23*cos(b);
    const u = r*cos(2*a), v = r*sin(2*a), z = .46*sin(b);
    const tilt = .47*sin(.7*t) + .5*(x-.5);
    loop.push([u, v*cos(tilt)-z*sin(tilt), z*cos(tilt)+v*sin(tilt)]);
  }
  loop.sort((a,b) => a[2]-b[2]);
  for (const [u,v,z] of loop) {
    const px = cx + scale*u, py = cy + scale*v, radius = scale*(.23+.045*z);
    const light = Math.round(62+z*33-v*9);
    const shade = ctx.createRadialGradient(px-radius*.4,py-radius*.5,0,px,py,radius);
    shade.addColorStop(0, "hsl(253 95% " + Math.min(98,light+25) + "%)");
    shade.addColorStop(.48, "hsl(255 78% " + light + "%)");
    shade.addColorStop(.88, "hsl(255 68% " + (light*.45) + "%)");
    shade.addColorStop(1, "hsl(265 84% " + light + "%)");
    ctx.fillStyle = shade;
    ctx.beginPath();
    ctx.arc(px,py,radius,0,2*PI);
    ctx.fill();
  }
}
function tick(now) {
  if (now-last >= 32) {
    t += Math.min(now-last, 50)*.00065;
    last = now;
    x += (tx-x)*.09;
    y += (ty-y)*.09;
    draw();
  }
  frame = requestAnimationFrame(tick);
}
function sync() {
  cancelAnimationFrame(frame);
  control.textContent = paused ? "Play motion" : "Pause motion";
  control.hidden = !visible;
  if (visible) {
    draw();
    if (!paused) frame = requestAnimationFrame(tick);
  }
}
canvas.onpointermove = e => { tx = e.offsetX/canvas.clientWidth; ty = e.offsetY/canvas.clientHeight; };
canvas.onpointerleave = () => { tx = ty = .5; };
control.onclick = () => { paused = !paused; sync(); };
new IntersectionObserver(([entry]) => { visible = entry.isIntersecting && canvas.clientWidth > 0; sync(); }).observe(canvas);
new ResizeObserver(draw).observe(canvas);
new MutationObserver(draw).observe(document.documentElement, {attributes:true,attributeFilter:["data-theme"]});
