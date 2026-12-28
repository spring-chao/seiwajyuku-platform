import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { menuActions } from "../src/utils/xiaoshu.mjs";
import { respond } from "../src/utils/xiaoshu-agent.mjs";
import { businessQuestions } from "../src/utils/xiaoshu-business.mjs";

const paths = Array.from(
  readFileSync(
    new URL("../src/router/modules/seiwajyuku.ts", import.meta.url),
    "utf8"
  ).matchAll(/path: "(\/operations\/[a-z-]+)"/g),
  m => m[1]
).filter(
  p => !/(account-management|identity-admin|checkin-management)$/.test(p)
);
const actions = menuActions(
  paths.map(path => ({ path, meta: { title: path.slice(12) } })),
  []
);
const units = [
  { id: "ks", name: "昆山分中心", unit_type: "REGIONAL_CENTER", is_active: 1 },
  {
    id: "cl",
    name: "示例一班",
    unit_type: "CLASS",
    parent_id: "ks",
    is_active: 1
  },
  { id: "other", name: "其他班", unit_type: "CLASS", is_active: 1 }
];
const day = "2026-12-31";
function setup() {
  const calls = [];
  const fixtures = {
    today: {
      day,
      action_total: 4,
      people_total: 2,
      today_people_count: 1,
      overdue_people_count: 1,
      completed_action_count: 3,
      completed_people_count: 2
    },
    renewal: {
      day,
      total: 8,
      today_count: 3,
      overdue_count: 2,
      support_needed_count: 1,
      next_step_missing_count: 0
    },
    tasks: { OPEN: 2, IN_PROGRESS: 3, CLOSED: 6 },
    enroll: {
      TOTAL: 250,
      PENDING_REVIEW: 224,
      PENDING_PAYMENT: 9,
      PENDING_CENTER: 1,
      PENDING_ENROLLMENT: 0
    },
    events: [1, 2].map(session_id => ({
      id: 1,
      session_id,
      title: "公开活动",
      event_date: day,
      status: "ACTIVE",
      org_unit_id: "ks",
      present_count: 5,
      registration_count: 7
    })),
    calendar: (y, m) => ({
      period: y + "-" + String(m).padStart(2, "0"),
      class_meeting_schedule: [
        {
          event_date: y === 2026 ? day : "2027-01-01",
          class_name: "示例一班",
          class_org_unit_id: "cl",
          status: "PLANNED"
        },
        {
          event_date: null,
          class_name: "其他班",
          class_org_unit_id: "other",
          status: "UNSCHEDULED"
        }
      ],
      courses: [{ event_date: day, title: "学习课程" }],
      activities: []
    }),
    meetings: { count: 12, pending: 3, more: false },
    org: { units },
    report: { version: 2, organizations: 5, total: 30, missing: 6 },
    volunteer: { members: 2, positions: 4 },
    staff: { active: 8 },
    resources: {
      classTopic: "班会主题",
      groupTopic: "学习主题",
      classQrs: [1],
      groupQrs: []
    },
    reflections: { total: 45 },
    settle: {
      storage_available: true,
      total_count: 5,
      status_counts: { PENDING_APPROVAL: 1, POSTED: 2, PARTIAL_FAILED: 0 }
    },
    ready: { storage_ready: true, formal_ready: false, blockers: [1] },
    knowledge: {
      items: [{ status: "pending", draft: { question: "private" } }]
    },
    files: [{ share_status: "published", filename: "private" }],
    health: { classes: [{ status: "BLOCKED" }] },
    config: { task_count: 12, review_status: "CONFIRMED" },
    review: {
      required_checkpoint_count: 6,
      confirmed_checkpoint_count: 5,
      status: "PENDING"
    }
  };
  const business = Object.fromEntries(
    Object.entries(fixtures).map(([id, data]) => [
      id,
      async (...args) => {
        calls.push([id, ...args]);
        return typeof data === "function" ? data(...args) : data;
      }
    ])
  );
  const tools = {
    today: day,
    business,
    can: () => true,
    catalog: async () => ({ units }),
    memory: async () => ({ read: () => ({}) })
  };
  const ask = (q, previous, visible = actions) =>
    respond(q, {
      previous,
      tools,
      actions: visible,
      load: () => assert.fail("FAQ " + q)
    });
  return { tools, ask, calls };
}
test("business directory and all visible page examples are executable without model calls", async () => {
  const { ask, tools, calls } = setup();
  const questions = businessQuestions(actions, tools);
  assert.equal(questions.length, 20);
  for (const a of actions) assert.ok(a.tip, a.path);
  const groups = (await ask("查业务")).follow;
  const reachable = [];
  for (const group of groups.slice(0, -1))
    reachable.push(...(await ask(group)).follow.slice(0, -1));
  assert.deepEqual(new Set(reachable), new Set(questions));
  for (const q of questions) {
    const n = calls.length;
    const result = await ask(q);
    assert.ok(calls.length > n, q + JSON.stringify(result));
    assert.ok(result.path, q);
    assert.doesNotMatch(
      JSON.stringify(result),
      /private|暂时无法|未取得|undefined|NaN/,
      q
    );
  }
  assert.equal(new Set(calls.map(c => c[0])).size, 20);
});
test("calendar uses dated sessions, planned vs missing classes, cross-year dates and scope", async () => {
  const { ask, calls } = setup();
  const r = await ask("帮我查一下昆山分中心今天有哪些班会");
  assert.match(r.text, /示例一班 · 计划班会/);
  assert.match((await ask("明天呢？", r)).text, /2027-01-01/);
  assert.match((await ask("本月有哪些班级没有排班会")).text, /其他班/);
  assert.match((await ask("本周有哪些班会")).text, /共 2 项/);
  assert.match((await ask("今天有哪些课程")).text, /学习课程/);
  assert.match((await ask("今天有多少人签到")).text, /多场次/);
  assert.match((await ask("今天有什么活动")).text, /共 1 项/);
  await ask("昆山分中心本月小组学习会提交情况");
  assert.deepEqual(calls.at(-1), ["meetings", "2026-12-01", day, units[0]]);
  assert.match((await ask("昆山今天有哪些班会")).text, /示例一班/);
  const enrolled = await ask("今天有多少入塾申请");
  assert.deepEqual(calls.at(-1), ["enroll", day, day]);
  assert.match(enrolled.text, /250/);
  await ask("上个月呢？", enrolled);
  assert.deepEqual(calls.at(-1), ["enroll", "2026-11-01", "2026-11-30"]);
  const report = await ask("本月经营数据填报情况");
  await ask("上个月呢", report);
  assert.deepEqual(calls.at(-1), ["report", 2026, 11]);
});
test("no broadening, sensitive access, mutation or fabricated zeros", async () => {
  const { ask, tools, calls } = setup();
  assert.match((await ask("明天有哪些待办")).text, /不支持/);
  assert.match((await ask("未知分中心本月班会有哪些")).text, /不能唯一/);
  assert.match((await ask("昆山分中心在岗专职人员有多少")).text, /不支持/);
  assert.match((await ask("今天活动的手机号")).text, /个人资料/);
  await ask("帮我修改本月经营数据");
  assert.match(
    (await ask("待审核的入塾申请有多少", undefined, [])).text,
    /权限/
  );
  tools.can = () => false;
  assert.deepEqual(businessQuestions(actions, tools), []);
  assert.match((await ask("今天有什么待办")).text, /权限/);
  assert.equal(calls.length, 0);
  tools.can = () => true;
  tools.business.enroll = async () => ({});
  assert.match((await ask("待审核的入塾申请有多少")).text, /无法核实/);
});
test("remembered scope is resolved again and explicit all overrides it", async () => {
  const { ask, tools, calls } = setup();
  tools.memory = async () => ({ read: () => ({ org: "ks" }) });
  const result = await ask("本月学习会提交情况");
  assert.equal(calls.at(-1)[3].id, "ks");
  assert.match(result.source, /昆山/);
  await ask("当前授权范围本月学习会提交情况");
  assert.equal(calls.at(-1)[3], undefined);
  tools.catalog = async () => ({ units: [] });
  assert.match((await ask("明天呢？", result)).text, /不能唯一/);
  assert.equal(calls.length, 2);
});
