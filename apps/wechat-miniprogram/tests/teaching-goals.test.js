const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const { test } = require("node:test");

const componentSource = readFileSync(
  require.resolve("../components/teaching-goals/index.js"), "utf8"
);

function createComponent(request) {
  let definition;
  vm.runInNewContext(componentSource, {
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
  await component.submit(action("no"));
  assert.equal(writes[1].decision, "no");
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
