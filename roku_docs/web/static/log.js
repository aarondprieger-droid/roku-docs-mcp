(function () {
  const el = document.getElementById("log");
  if (!el || el.dataset.bound === el.dataset.job) return;
  el.dataset.bound = el.dataset.job;
  el.scrollTop = el.scrollHeight;
  if (el.dataset.live !== "1") return;
  const have = el.textContent ? el.textContent.split("\n").length : 0;
  let skip = have;  // the server re-sends from line 0; skip what is already rendered
  const es = new EventSource("/sync/stream/" + el.dataset.job);
  es.onmessage = (e) => {
    if (skip > 0) { skip--; return; }
    el.textContent += (el.textContent ? "\n" : "") + JSON.parse(e.data);
    el.scrollTop = el.scrollHeight;
  };
  es.addEventListener("done", (e) => {
    es.close();
    const d = JSON.parse(e.data);
    const s = document.getElementById("log-status");
    if (s) s.textContent = "Finished (exit " + d.code + (d.cancelled ? ", stopped" : "") + ").";
    // refresh buttons + history once the job ends (only on the sync page)
    if (window.htmx && document.getElementById("sync-panel"))
      setTimeout(() => htmx.ajax("GET", "/sync/panel", { target: "#sync-panel", swap: "outerHTML" }), 600);
  });
  es.onerror = () => es.close();
})();
