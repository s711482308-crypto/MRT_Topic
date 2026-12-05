import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { after, test } from "node:test";
import { createServer } from "vite";

const root = fileURLToPath(new URL("../../", import.meta.url));
const frontend = fileURLToPath(new URL("../", import.meta.url));
const vite = await createServer({ root: frontend, configFile: false, logLevel: "error", optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true, hmr: false, watch: null } });
after(() => vite.close());
const graph = await vite.ssrLoadModule("/src/features/workflow/domain/pipeline-graph.ts");
const { showFrameAlert } = await vite.ssrLoadModule("/src/features/monitoring/presentation/overlay.ts");
const { FrameClock } = await vite.ssrLoadModule("/src/features/monitoring/domain/frame-clock.ts");
const { PlaybackCompletion } = await vite.ssrLoadModule("/src/features/monitoring/application/playback-completion.ts");
const { ApiError, api } = await vite.ssrLoadModule("/src/shared/http/api.ts");

function fixture(operation, payload) {
  const interpreter = process.platform === "win32" ? "backend/.venv/Scripts/python.exe" : "backend/.venv/bin/python";
  const result = spawnSync(interpreter, ["-B", "frontend/tests/workflow_fixture.py", operation],
    { cwd: root, input: JSON.stringify(payload), encoding: "utf8" });
  assert.ifError(result.error);
  assert.equal(result.status, 0, result.stderr);
  return JSON.parse(result.stdout);
}

test("the backend and editor preserve explicit upstream output and accept omitted node defaults", () => {
  const loaded = fixture("load");
  const { configuration, catalog, root_ports, revision } = loaded.document;
  const draft = graph.readWorkflowConfiguration(configuration);
  const nodes = graph.pipelineNodes(draft);
  assert.deepEqual(nodes.find((node) => node.id === "detached").connections, {});
  assert.deepEqual(nodes.find((node) => node.id === "first").config, {});
  assert.deepEqual(graph.pipelineIssues(draft, catalog, root_ports), []);
  draft.defaults.confidence = 0.41;
  const applied = graph.normalizeAnalysisOutput(draft, catalog, root_ports);
  assert.deepEqual(applied.workflow.outputs.analysis, { node_id: "first", port: "analysis" });
  const saved = fixture("save", { configuration: applied, revision });
  assert.deepEqual(saved.active, loaded.active);
  assert.deepEqual(saved.document.configuration.workflow.outputs, applied.workflow.outputs);
  assert.equal(saved.document.configuration.defaults.confidence, 0.41);
  const auto = graph.setAnalysisOutput(draft, null);
  assert.deepEqual(graph.normalizeAnalysisOutput(auto, catalog, root_ports).workflow.outputs.analysis,
    { node_id: "tail", port: "analysis" });
  const branched = graph.putNode(auto, graph.cloneWorkflowNode(auto, nodes.find((node) => node.id === "tail"), true));
  assert.ok(graph.pipelineIssues(branched, catalog, root_ports).some((issue) => issue.key === "pipelineAnalysisFlowAmbiguous"));
  const selected = graph.setAnalysisOutput(branched, { node_id: "tail_copy", port: "analysis" });
  assert.deepEqual(graph.pipelineIssues(selected, catalog, root_ports), []);
  assert.deepEqual(fixture("save", { configuration: selected, revision }).active, ["first", "tail_copy"]);
  const missing = graph.setAnalysisOutput(draft, { node_id: "missing", port: "analysis" });
  assert.equal(graph.normalizeAnalysisOutput(missing, catalog, root_ports), missing);
  assert.ok(graph.pipelineIssues(missing, catalog, root_ports).some((issue) => issue.key === "pipelineAnalysisOutputUnavailable"));
  const detached = graph.setAnalysisOutput(draft, { node_id: "detached", port: "analysis" });
  assert.ok(graph.pipelineIssues(detached, catalog, root_ports).some((issue) => issue.key === "pipelineAnalysisOutputUnavailable"));
  assert.throws(() => fixture("save", { configuration: detached, revision }), /must depend on the frame source/);
});

test("malformed workflow entries are preserved until a corrected draft is saved", () => {
  const originalWorkflow = {
    nodes: [null, { id: "first", kind: "first", connections: null }, { id: "plugin", kind: "future_provider" }],
    outputs: { analysis: { node_id: "first", port: "analysis" } },
  };
  const { document } = fixture("load", { originalWorkflow });
  const { configuration, catalog, root_ports, revision } = document;
  const draft = graph.readWorkflowConfiguration(configuration);
  assert.equal(draft.workflow.nodes[0], null);
  assert.equal(draft.workflow.nodes[1].connections, null);
  assert.equal(draft.workflow.nodes[2].kind, "future_provider");
  assert.deepEqual(graph.pipelineIssues(draft, catalog, root_ports), [
    { key: "pipelineInvalidWorkflowShape", node: "", path: "workflow.nodes[0]" },
  ]);
  const repaired = structuredClone(draft);
  repaired.workflow.nodes.shift();
  assert.equal(graph.workflowStructureIssue(repaired), "workflow.nodes[0].connections");
  repaired.workflow.nodes[0].connections = { frame: { node_id: null, port: "frame" } };
  assert.equal(graph.workflowStructureIssue(repaired), null);
  assert.ok(graph.pipelineIssues(repaired, catalog, root_ports).some((issue) => issue.key === "pipelineUnknownKind"));
  repaired.workflow.nodes.pop();
  assert.deepEqual(graph.pipelineIssues(repaired, catalog, root_ports), []);
  assert.deepEqual(fixture("save", { originalWorkflow, revision, configuration: repaired }).active, ["first"]);
  assert.equal(graph.readWorkflowConfiguration(null), null);
  assert.equal(graph.workflowStructureIssue(null), "configuration");
});

test("each source badge follows its exact RTP frame even when no boxes are present", () => {
  function source(run) {
    const clock = new FrameClock();
    const badge = { textContent: "", hidden: true, attributes: new Map(),
      getAttribute(key) { return this.attributes.get(key) ?? null; },
      setAttribute(key, value) { this.attributes.set(key, value); },
      removeAttribute(key) { this.attributes.delete(key); } };
    return { badge, accept(pts, level) {
      clock.accept({ type: "frame", run_id: run, sequence: pts + 1, pts, source_timestamp: pts,
        width: 10, height: 10, persons: [], objects: [], alert_level: level }, run);
    }, present(pts) { showFrameAlert(badge, clock.frameAt(pts)?.alert_level, (key) => key); } };
  }
  const first = source("a"), second = source("b");
  first.accept(0, "extreme"); first.present(0);
  second.accept(0, "alert"); second.present(0);
  assert.deepEqual([first.badge.textContent, second.badge.textContent], ["levelExtreme", "levelAlert"]);
  second.present(1);
  assert.equal(second.badge.hidden, true);
  assert.equal(second.badge.textContent, "");
  assert.equal(first.badge.hidden, false);
  for (const [pts, level] of [[1, "normal"], [2, "unknown"], [3, null]]) {
    first.accept(pts, level); first.present(pts);
    assert.equal(first.badge.hidden, true);
  }
});

test("playback ACK waits for the exact final frame and handles explicit empty playback", () => {
  let nextTimer = 0;
  const timers = new Map();
  const originalWindow = globalThis.window;
  globalThis.window = {
    setTimeout(fn, delay) { const id = ++nextTimer; timers.set(id, { fn, delay }); return id; },
    clearTimeout(id) { timers.delete(id); },
  };
  try {
    let closed = 0;
    const sent = [];
    const channel = Object.assign(new EventTarget(), {
      readyState: "open", bufferedAmount: 1, send(value) { sent.push(JSON.parse(value)); },
    });
    const completion = new PlaybackCompletion(() => closed++);
    const ended = { type: "playback-ended", run_id: "a" };
    assert.equal(completion.request(ended, "a", channel), false);
    assert.equal(timers.size, 0);
    assert.equal(completion.request({ ...ended, sequence: null, pts: null }, "a", channel), true);
    assert.equal(closed, 1);
    assert.deepEqual(sent, []);
    assert.equal(timers.size, 0);

    assert.equal(completion.request({ ...ended, sequence: 4, pts: 3000 }, "a", channel), true);
    completion.observe({ sequence: 4, pts: 2000 }, channel);
    completion.observe({ sequence: 3, pts: 3000 }, channel);
    assert.deepEqual(sent, []);
    completion.observe({ sequence: 4, pts: 3000 }, channel);
    assert.deepEqual(sent, [{ type: "final-frame-presented", sequence: 4, pts: 3000 }]);
    assert.equal(timers.size, 1);
    channel.bufferedAmount = 0;
    channel.dispatchEvent(new Event("bufferedamountlow"));
    [...timers.values()].find(({ delay }) => delay === 0).fn();
    assert.equal(closed, 2);
    assert.equal(timers.size, 0);
  } finally {
    if (originalWindow === undefined) delete globalThis.window;
    else globalThis.window = originalWindow;
  }
});

test("HTTP 422 keeps validation details and preserves application error codes", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => new Response(JSON.stringify({
    detail: [{ loc: ["body", "device"], msg: "Field required", input: { secret: "not part of the error message" } }],
  }), { status: 422 }));
  await assert.rejects(api("/api/sources/cameras", { method: "POST" }), (error) =>
    error instanceof ApiError && error.code === "validation" && error.status === 422 && error.detail === "body.device: Field required");
  fetch.mock.mockImplementation(async () => new Response(JSON.stringify({
    error: { code: "pipeline_configuration_invalid", detail: "Invalid connection" },
  }), { status: 422 }));
  await assert.rejects(api("/api/pipeline", { method: "PUT" }), (error) =>
    error instanceof ApiError && error.code === "pipeline_configuration_invalid" && error.detail === "Invalid connection");
});
