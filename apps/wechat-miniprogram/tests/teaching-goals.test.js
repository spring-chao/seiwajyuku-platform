const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const { test } = require("node:test");

const componentSource = readFileSync(
  require.resolve("../components/teaching-goals/index.js"), "utf8"
);

function createComponent(request, wx = {}) {
  let definition;
  vm.runInNewContext(componentSource, {
    wx,
    Component: options => { definition = options; },
    require: () => ({ request })
  });
  return {
    properties: { automatic: true },
    data: { ...definition.data },
    setData(values) { Object.assign(this.data, values); },
    ...definition.methods
  };
}

function action(decision) {
  return { currentTarget: { dataset: { decision } } };
}

test("teaching goals advance one at a time after a saved response or deferral", async () => {
  const writes = [];
  const component = createComponent(async (_, options) => {
    if (options.method === "PUT") {
      writes.push(options.data);
      return { success: true };
    }
    return { data: [
      { binding_id: 12, code: "old-question", prompt: true },
      { binding_id: 12, code: "already-answered", prompt: false },
      { binding_id: 12, code: "current-question", prompt: true }
    ] };
  });

  await component.loadGoals();
  assert.equal(component.data.question.code, "old-question");
  assert.equal(component.data.total, 2);
  await component.submit(action("later"));
  assert.equal(writes[0].decision, "later");
  assert.equal(component.data.question.code, "current-question");
  assert.equal(component.data.progress, 2);
  await component.submit(action("yes"));
  assert.equal(writes[1].decision, "yes");
  assert.equal(component.data.question, null);
});

test("failed saves keep the current question available for retry", async () => {
  const component = createComponent(async (_, options) => {
    if (options.method === "PUT") throw new Error("offline");
    return { data: [{ binding_id: 12, code: "old-question", prompt: true }] };
  });

  await component.loadGoals();
  await component.submit(action("yes"));
  assert.equal(component.data.question.code, "old-question");
  assert.equal(component.data.saving, false);
  assert.match(component.data.error, /重试/);
});


test("monthly automatic reminder is separate from manual self-assessment", async () => {
  const storage = new Map();
  const wx = { getStorageSync: key => storage.get(key), setStorageSync: (key, v) => storage.set(key, v) };
  const item = { key: "g", prompt: true, reminder_key: "member", reminder_slot: "2026-12" };
  const request = async () => ({ data: [item] });
  const first = createComponent(request, wx);
  await first.loadGoals();
  assert.equal(first.data.question.key, "g");
  first.close();
  assert.equal(first.data.panelOpen, false);
  const next = createComponent(request, wx);
  await next.loadGoals();
  assert.equal(next.data.question, null);
  await next.loadGoals(true);
  assert.equal(next.data.panelOpen, true);
  assert.equal(next.data.incomplete, 1);
  next.editGoal({ currentTarget: { dataset: { key: "g" } } });
  await next.submit(action("yes"));
  assert.equal(next.data.items[0].achieved, true);
  assert.equal(next.data.completed, 1);
  assert.equal(next.data.incomplete, 0);
  next.editGoal({ currentTarget: { dataset: { key: "g" } } });
  await next.submit(action("later"));
  assert.equal(next.data.completed, 1);
  assert.equal(next.data.incomplete, 0);
  assert.equal(next.data.items[0].achieved, true);
  next.close();
  item.reminder_slot = "2027-01";
  await next.loadGoals();
  assert.equal(next.data.question.key, "g");
});

test("anniversary list excludes overdue and future people from the pending count", async () => {
  let page;
  const anniversaries = [8, 9, 16, 17, 23, 24].map(day => ({
    due_date: "2026-12-" + String(day).padStart(2, "0"), send_status: "PENDING"
  }));
  const helpers = {
    request: async () => ({ data: { as_of: "2026-12-16", anniversaries } }),
    showPrivatePage() {}, hidePrivatePage(p, patch) { p.setData(patch); },
    beginPrivateRequest: () => () => true
  };
  vm.runInNewContext(readFileSync(require.resolve("../pages/operations/today-actions.js"), "utf8"), {
    Page: options => { page = options; }, require: () => helpers
  });
  page.setData = patch => Object.assign(page.data, patch);
  await page.load();
  assert.equal(page.data.anniversaries.length, 2);
  assert.equal(page.data.upcomingAnniversaries.length, 2);
  assert.equal(page.data.showUpcoming, false);
  page.toggleUpcoming();
  assert.equal(page.data.showUpcoming, true);
  assert.equal(page.data.summary.pending_action_count, 2);
  page.onHide();
  assert.equal(page.data.showUpcoming, false);
});

test("automatic questions stay neutral, manual updates reflect only saved answers", async () => {
  const items = [null, true, false].map((achieved, key) => ({ key, achieved, prompt: true }));
  const component = createComponent(async () => ({ data: items }));
  await component.loadGoals();
  for (const item of items) {
    assert.equal(component.data.selection, "");
    component.nextQuestion();
  }
  await component.loadGoals(true);
  for (const item of items) {
    component.editGoal({ currentTarget: { dataset: { key: item.key } } });
    assert.equal(component.data.selection, ["", "yes", ""][item.key]);
    component.close();
  }
});

test("稍后填写 keeps an unanswered goal open for a later manual completion", async () => {
  const template = readFileSync(require.resolve("../components/teaching-goals/index.wxml"), "utf8");
  assert.match(template, /data-decision="later" bindtap="submit">稍后填写/);
  assert.doesNotMatch(template, /未完成|跳过本项|data-decision="no"/);
  const writes = [];
  const component = createComponent(async (path, options) => {
    if (options.method === "PUT") writes.push(options.data.decision);
    return { data: [{ key: "a", achieved: null }] };
  });
  await component.loadGoals(true);
  const event = { currentTarget: { dataset: { key: "a" } } };
  component.editGoal(event);
  await component.submit(action("later"));
  assert.equal(component.data.items[0].achieved, null);
  component.editGoal(event);
  assert.equal(component.data.selection, "");
  await component.submit(action("yes"));
  assert.deepEqual(writes, ["later", "yes"]);
  assert.equal(component.data.completed, 1);
});
