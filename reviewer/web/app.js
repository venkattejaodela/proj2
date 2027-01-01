const $ = id => document.getElementById(id);
function theme(value) {
  document.documentElement.dataset.theme = value;
  $("theme").textContent = value === "dark" ? "Light mode" : "Dark mode";
}
theme(localStorage.getItem("theme") || "dark");
$("theme").onclick = () => {
  theme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
  localStorage.setItem("theme", document.documentElement.dataset.theme);
};
const node = (tag, text) => {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
};
let config, token = "", selected, timer, generation = 0;
const notify = message => { $("notice").textContent = message; };

function reset() {
  generation++;
  clearTimeout(timer);
  selected = token = "";
  $("auth").reset();
  $("review").reset();
  $("kind").onchange();
  $("history").replaceChildren();
  $("details").replaceChildren();
  $("workspace").hidden = $("logout").hidden = true;
  $("login").hidden = false;
  $("submit").disabled = false;
  $("refresh").disabled = false;
  $("probe").hidden = true;
  $("logout").textContent = "Sign out";
  notify("");
}

async function api(path, body) {
  const response = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: {Authorization: "Bearer " + token, "Content-Type": "application/json"},
    body: body ? JSON.stringify(body) : undefined
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    if ([401,403].includes(response.status)) reset();
    throw Error(typeof data?.detail === "string" ? data.detail : response.status === 422
      ? "Check the repository and change reference." : "Request failed (HTTP " + response.status + "). Try again.");
  }
  if (data === null) throw Error("The server returned an unreadable response.");
  if (path === "/reviews" && !body) {
    const skipped = response.headers.get("X-Skipped-Reviews");
    notify(skipped ? "Saved reviews that could not be loaded: " + skipped + ". No data was deleted." : "");
  }
  return data;
}

function describe(job) {
  const t = job.target;
  return t.repository + (t.pr ? " #" + t.pr : " @ " + t.commit.slice(0, 10));
}

function details(job) {
  const r = job?.report;
  $("metrics").replaceChildren(...[
    ["Files reviewed", r?.files_with_chunks], ["Findings", r?.findings.length],
    ["Model requests", r?.usage.requests ?? job?.requests_sent], ["Reported tokens", r && r.usage.input_tokens + r.usage.output_tokens]
  ].map(([label, count]) => {
    const block = node("div", "");
    block.append(node("div", count?.toLocaleString() ?? "—"), node("small", label));
    return block;
  }));
  const panel = $("details");
  panel.replaceChildren(node("h2", job ? describe(job) : "No review selected"));
  if (!job) return panel.append(node("p", "Start a review above to see findings and suggested fixes."));
  const seconds = Math.max(0, Math.floor((Date.now()-Date.parse(job.created_at))/1000));
  panel.append(node("p", job.status === "running"
    ? (job.stage || "Review in progress") + " · " + Math.floor(seconds/60) + "m " + seconds%60 + "s elapsed"
    : job.status));
  if (job.status === "running" && job.stage && !["Stopping", "Saving review"].includes(job.stage)) {
    const stop = node("button", "Stop review");
    stop.onclick = async () => {
      stop.disabled = true;
      try {
        const result = await api("/reviews/" + job.id + "/stop", {});
        if (selected === job.id) details(result);
      } catch (error) {
        notify(error.message);
        stop.disabled = false;
      }
    };
    panel.append(stop);
  }
  const report = job.report;
  for (const message of [job.storage_warning, job.error, ...(report?.failures || []).map(f => f.stage + ": " + f.detail)]) {
    if (message) {
      const warning = node("p", message);
      warning.className = "warning";
      panel.append(warning);
    }
  }
  if (!report) return;
  if (report.skipped_files.length) panel.append(node("p", "Skipped: " + report.skipped_files.join(", ")));
  if (report.status === "complete" && !report.findings.length) panel.append(node("h3", "No findings in reviewed changes"));
  for (const finding of report.findings) {
    const item = document.createElement("article");
    item.append(node("small", (finding.severity + " / " + finding.category.replaceAll("_", " ")).toUpperCase()),
      node("h3", finding.issue_summary),
      node("code", finding.file_path + ":" + finding.line_number + " · " + finding.line_side),
      node("p", "Suggested fix — " + finding.suggested_fix));
    panel.append(item);
  }
}

function paint(jobs) {
  const list = $("history");
  list.replaceChildren();
  const active = jobs.find(j => j.id === selected) || jobs[0];
  selected = active?.id;
  if (!active) list.append(node("p", "No reviews yet."));
  for (const job of jobs) {
    const button = node("button", describe(job));
    button.setAttribute("aria-current", String(job.id === selected));
    button.append(node("time", job.status + " · " + (job.created_at ? new Date(job.created_at).toLocaleString() : "Saved sample")));
    button.onclick = () => { selected = job.id; paint(jobs); };
    list.append(button);
  }
  details(active);
  $("submit").disabled = !token || jobs.some(j => j.status === "running");
}

function poll(jobs, current) {
  const index = jobs.findIndex(j => j.status === "running");
  if (index < 0) return;
  timer = setTimeout(async () => {
    try {
      const job = await api("/reviews/" + jobs[index].id);
      if (current !== generation) return;
      jobs[index] = job;
      paint(jobs);
      poll(jobs, current);
    } catch (error) {
      if (current === generation || !token) notify(error.message + " Use Refresh to retry.");
    }
  }, 4000);
}

async function refresh(initial) {
  clearTimeout(timer);
  const current = ++generation;
  try {
    const jobs = await api("/reviews");
    if (current !== generation) return;
    if (initial) {
      selected = initial.id;
      if (!jobs.some(j => j.id === selected)) jobs.unshift(initial);
    }
    $("login").hidden = true;
    $("workspace").hidden = $("logout").hidden = false;
    $("probe").hidden = !config.url;
    paint(jobs);
    poll(jobs, current);
  } catch (error) {
    if (current === generation || !token) notify(error.message);
    $("submit").disabled = false;
  }
}

$("kind").onchange = () => {
  const pr = $("kind").value === "pr";
  $("ref").value = "";
  $("reference").textContent = pr ? "PR number" : "Commit SHA";
  $("ref").pattern = pr ? "[1-9][0-9]*" : "[a-fA-F0-9]{40}";
  $("ref").placeholder = pr ? "42" : "40 characters";
};
$("review").onsubmit = async event => {
  event.preventDefault();
  $("submit").disabled = true;
  const kind = $("kind").value;
  const ref = $("ref").value;
  const session = token;
  try {
    const job = await api("/reviews", {repository: $("repo").value.trim(), [kind]: kind === "pr" ? Number(ref) : ref});
    if (session === token) await refresh(job);
  } catch (error) {
    notify(error.message);
    $("submit").disabled = false;
  }
};
$("sample").onclick = async () => {
  try {
    const job = await (await fetch("/sample.json")).json();
    reset();
    $("login").hidden = true;
    $("workspace").hidden = $("logout").hidden = false;
    $("logout").textContent = "Exit preview";
    paint([job]);
    $("submit").disabled = $("refresh").disabled = true;
    notify("Read-only sample from the pytest benchmark. Exit preview to sign in.");
  } catch { notify("Sample unavailable."); }
};
$("refresh").onclick = () => refresh();
$("probe").onclick = async () => {
  const session = token;
  $("probe").disabled = true;
  try {
    await api("/database/check", {});
    if (session === token) notify("Supabase verified. Test row written, read and rolled back.");
  } catch (error) {
    notify(error.message);
  } finally {
    $("probe").disabled = false;
  }
};
$("logout").onclick = () => {
  if (token && config.url) fetch(config.url + "/auth/v1/logout?scope=local", {
    method: "POST", headers: {apikey: config.key, Authorization: "Bearer " + token}
  }).catch(() => {});
  reset();
};
$("auth").onsubmit = async event => {
  event.preventDefault();
  const password = $("secret").value;
  $("secret").value = "";
  try {
    if (config.url) {
      const response = await fetch(config.url + "/auth/v1/token?grant_type=password", {
        method: "POST", headers: {apikey: config.key, "Content-Type": "application/json"},
        body: JSON.stringify({email: $("email").value.trim(), password})
      });
      if (!response.ok) throw Error("Sign-in failed. Check your Supabase email and password.");
      token = (await response.json()).access_token;
    } else token = password.trim();
    await refresh();
  } catch (error) { notify(error.message); }
};
try {
  config = await (await fetch("/config")).json();
  $("mode").textContent = config.url ? "Supabase" : "Local session";
  $("emailLabel").hidden = !config.url;
  $("email").required = Boolean(config.url);
  $("credential").textContent = config.url ? "Password" : "Local access token";
  $("hint").textContent = config.url ? "Use your reviewer account." : "Enter the temporary token printed by start-api.ps1.";
  $("auth").hidden = false;
} catch { notify("Cannot load dashboard settings. Restart the API."); }
