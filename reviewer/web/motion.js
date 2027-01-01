// Render a deterministic filament sculpture once. Only transforms animate.
const canvas = document.querySelector("#field");
const stage = document.querySelector(".visual");
const toggle = document.querySelector("#motion");
const ctx = canvas.getContext("2d");
const {cos, sin, PI} = Math;
const size = navigator.hardwareConcurrency <= 4 || innerWidth < 650 ? 620 : 1080;
canvas.width = canvas.height = size;
ctx.scale(size/800, size/800);
ctx.translate(400, 400);
let seed = 58;
function random() {
  seed = (seed * 16807) % 2147483647;
  return seed / 2147483647;
}
const ink = ctx.createLinearGradient(-220,-180,230,180);
for (const [p,c] of [[0,"#bd81ff"],[.24,"#7558ff"],[.48,"#5576ff"],[.68,"#01cde8"],[1,"#76fff1"]]) {
  ink.addColorStop(p,c);
}
ctx.globalCompositeOperation = "lighter";
ctx.strokeStyle = ink;
ctx.fillStyle = ink;
function project(a, phase, jitter) {
  const wave = 3*a + phase + .5*sin(2*a);
  const radius = 198 + (78+jitter)*cos(wave) + 27*sin(3*a+.6);
  const z = (86+jitter)*sin(wave) + 38*cos(2*a);
  return [radius*cos(a)+z*.21, radius*sin(a)*.84 + z*.54];
}
for (let i=0; i<250; i++) {
  const phase = 2*PI*i/250;
  const jitter = (random()-.5)*(i%6 ? 9 : 86);
  ctx.lineWidth = i%8 ? .68 : 1.5;
  ctx.globalAlpha = i%6 ? .35 : .1;
  ctx.beginPath();
  for (let n=0; n<=300; n++) {
    const a = n*PI/150;
    const [x,y] = project(a,phase,jitter);
    ctx.lineTo(x,y);
    if (random()<.045) {
      const s = random()*2.6;
      ctx.fillRect(x+(random()-.5)*80,y+(random()-.5)*80,s,s);
    }
  }
  ctx.stroke();
}
// A small static crop keeps the workspace free of continuous animation.
const mark = document.querySelector("#mark");
mark.getContext("2d").drawImage(canvas, 0, -105, 420, 420);
const reduce = matchMedia("(prefers-reduced-motion: reduce)");
let paused = reduce.matches || Boolean(navigator.connection?.saveData);
let visible = false;
function sync() {
  stage.classList.toggle("still", paused || !visible || document.hidden);
  toggle.textContent = paused ? "Play motion" : "Pause motion";
  toggle.hidden = document.querySelector("#login").hidden;
}
toggle.onclick = () => { paused = !paused; sync(); };
reduce.onchange = () => { paused = reduce.matches; sync(); };
document.addEventListener("visibilitychange", sync);
new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; sync(); }).observe(stage);
new MutationObserver(sync).observe(document.querySelector("#login"), {attributes:true, attributeFilter:["hidden"]});
sync();
