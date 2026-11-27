// Reads {control, values, steps:[{t, hands, cmd}], landmarks:[...]} on stdin,
// runs handfx/web/controller.js, prints results as JSON.
import { Controller, observe, uToCc, defaultParams, PARAMS } from "../../handfx/web/controller.js";
let input = "";
process.stdin.on("data", (d) => (input += d));
process.stdin.on("end", () => {
  const job = JSON.parse(input);
  const ctl = new Controller(job.control, job.values, "space", job.aspect);
  const out = [];
  for (const s of job.steps) {
    if (s.cmd === "arm") ctl.arm();
    else if (s.cmd === "disarm") ctl.disarm();
    else if (s.cmd) ctl.setMode(s.cmd);
    const st = ctl.update(s.t, s.hands);
    out.push([st.state, st.selected, PARAMS.map((p) => st.values[p]), st.events]);
  }
  const obs = job.landmarks.map((l) => observe(l.raw, l.aspect, l.swap));
  const p = defaultParams();
  const ccs = job.us.map((u) => PARAMS.map((k) => uToCc(u, p[k])));
  console.log(JSON.stringify({ out, obs, ccs }));
});
