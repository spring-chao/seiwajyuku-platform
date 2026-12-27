import test from "node:test";
import assert from "node:assert/strict";
import { respond } from "../src/utils/xiaoshu-agent.mjs";
import { preferences } from "../src/utils/xiaoshu-memory.mjs";
import { searchPublic } from "../src/utils/xiaoshu-web.mjs";
import { concepts } from "../src/utils/xiaoshu-concepts.mjs";

function harness() {
  const cache = new Map(),
    storage = {
      getItem: k => cache.get(k),
      setItem: (k, v) => cache.set(k, v),
      removeItem: k => cache.delete(k)
    };
  const memory = id => preferences(storage, id);
  const units = [
    { id: "ks", name: "昆山分中心", unit_type: "REGIONAL_CENTER" },
    { id: "cl", name: "示例一班", parent_id: "ks", unit_type: "CLASS" }
  ];
  const calls = [];
  const access = {
    catalog: async () => ({ units }),
    count: async p => {
      calls.push(p);
      return 21;
    }
  };
  const tools = {
    can: () => true,
    catalog: access.catalog,
    memory: async () => memory(1),
    today: "2026-01-12",
    explain: async p => {
      calls.push(p);
      return "公开示例";
    },
    renewals: async year => ({
      year,
      rows: [
        { org_unit_id: "ks", status: "RENEWED", due_month: 1, count: 3 },
        { org_unit_id: "ks", status: "DEFERRED", due_month: 1, count: 2 },
        { org_unit_id: "other", status: "RENEWED", due_month: 1, count: 1 }
      ]
    }),
    credits: async () => ({ entry_count: 28, total_points: "35.50" }),
    sessions: async ym =>
      [1, 2].map(session_id => ({
        id: 10,
        session_id,
        study_org_unit_id: "cl",
        class_name: "示例一班",
        activity_type: "CLASS_MEETING",
        event_date: ym + "-03",
        registration_count: 10,
        present_count: 9,
        overall_registration_count: 10,
        overall_member_present_count: 8,
        overall_member_participation_rate: 80,
        overall_present_count: 9,
        overall_participation_rate: 90
      })),
    brief: async (year, month) => ({
      year,
      month,
      new_members: 6,
      issues: {
        missing_join_date_count: 1,
        unscheduled_class_count: 2,
        unlinked_class_meeting_count: 0,
        duplicate_class_node_count: 0,
        invalid_direct_root_class_count: 0
      }
    })
  };
  const ask = (input, previous) =>
    respond(input, {
      previous,
      access,
      tools,
      actions: [{ path: "/operations/members", title: "学员管理" }],
      load: () => assert.fail("unexpected FAQ request")
    });
  return { ask, tools, access, cache, calls, memory, units };
}

test("memory is explicit, local, strictly projected and scoped to a stable account", async () => {
  const { ask, cache, memory, units, calls } = harness();
  assert.equal(cache.size, 0);
  await ask("记住我常用昆山分中心");
  await ask("记住以后详细回答");
  assert.deepEqual(memory(1).read(), { style: "detail", org: "ks" });
  assert.deepEqual(memory(2).read(), {});
  assert.match((await ask("查看记忆")).text, /昆山分中心/);
  await ask("在册多少人");
  assert.equal(calls.at(-1).management_org_unit_id, "ks");
  await ask("当前授权范围在册多少人");
  assert.equal(calls.at(-1).management_org_unit_id, undefined);
  await ask("记住这个账号的手机号");
  await ask("记住未知分中心");
  assert.ok(!JSON.stringify([...cache]).includes("昆山"));
  units.length = 0;
  assert.match((await ask("在册多少人")).text, /未能/);
  assert.equal(calls.length, 2);
  assert.doesNotMatch((await ask("查看记忆")).text, /昆山/);
  await ask("忘记常用组织");
  assert.deepEqual(memory(1).read(), { style: "detail" });
  await ask("清除全部记忆");
  assert.equal(cache.size, 0);
});
test("model receives only canonical public topics, tasks and the chosen style", async () => {
  const { ask, calls } = harness();
  await ask("记住详细回答");
  const result = await ask("小塾，什么是 PDCA？");
  assert.deepEqual(calls[0], {
    topic: "PDCA",
    task: "explain",
    style: "detail"
  });
  await ask("再举个例子", result);
  assert.equal(calls[1].task, "example");
  await ask("怎么落地？", result);
  assert.equal(calls[2].task, "plan");
  await ask("学员手机 PDCA");
  assert.equal(calls.length, 3);
  for (const topic of concepts) assert.ok(topic.length >= 2);
});
test("public search requires a separate action, sends keywords only and only renders safe links", async () => {
  const { ask, calls } = harness();
  const pending = await ask("联网查 PDCA");
  assert.equal(pending.search, "PDCA");
  for (const q of [
    "联网查 昆山分中心",
    "联网查 我们的续费",
    "联网查 手机号",
    "联网查 https://example.invalid/",
    "联网查 数字123456"
  ])
    assert.equal((await ask(q)).search, undefined);
  assert.deepEqual(calls, []);
  const urls = [];
  const reply = await searchPublic(
    pending.search,
    undefined,
    async (url, opts) => {
      urls.push(url);
      assert.equal(opts.credentials, "omit");
      assert.equal(opts.referrerPolicy, "no-referrer");
      assert.ok(!opts.headers && !opts.body);
      if (url.includes("crossref")) throw Error("unavailable");
      return {
        ok: true,
        json: async () => ({
          pages: [
            {
              id: 3,
              title: "示例",
              excerpt: "<b>例</b>子",
              url: "javascript:alert(1)"
            }
          ]
        })
      };
    }
  );
  assert.equal(urls.length, 2);
  assert.ok(urls.every(u => u.includes("PDCA")));
  assert.equal(reply.links[0].excerpt, "例子");
  assert.ok(reply.links[0].url.startsWith("https://zh.wikipedia.org/"));
  assert.match(reply.text, /部分来源/);
  await assert.rejects(searchPublic("分中心"));
});
test("monthly renewal, scoped headcounts, class deduplication and status across calendar year", async () => {
  const { ask, tools } = harness();
  assert.match((await ask("本月续费率")).text, /66.7%/);
  await ask("记住常用组织是昆山分中心");
  assert.match((await ask("本月续费率")).text, /60.0%/);
  assert.match((await ask("当前授权范围本月续费率")).text, /66.7%/);
  assert.match((await ask("班会出勤率")).text, /80.0%/);
  assert.match((await ask("本月班会出勤率")).text, /80.0%/);
  const first = await ask("示例一班本月出勤率");
  assert.match(first.text, /1 场.*\n.*80.0%/);
  assert.match((await ask("上个月呢？", first)).text, /2025年12月.*\n.*80.0%/);
  assert.match((await ask("本月活动签到率")).text, /90.0%/);
  assert.match((await ask("班会整体参会率")).text, /90.0%/);
  tools.renewals = async year => ({ year, rows: [] });
  assert.match((await ask("今年续费完成率")).text, /不计算/);
  assert.match((await ask("未授权一班出勤率")).text, /无法确认/);
});
test("ledger totals, data quality and new joins do not invent growth or expand scope", async () => {
  const { ask, tools } = harness();
  assert.match((await ask("学分统计")).text, /35.50 分/);
  assert.match((await ask("本月新增学员")).text, /新增入塾 6 人/);
  assert.match((await ask("上月异常分析")).text, /未排班会的班级 2/);
  assert.match((await ask("昆山分中心本月新增学员")).text, /仅支持/);
  tools.can = () => false;
  for (const q of [
    "学分统计",
    "本月活动签到率",
    "班会出勤率",
    "本月续费率",
    "本月新增学员",
    "异常分析"
  ])
    assert.match((await ask(q)).text, /权限/);
});
