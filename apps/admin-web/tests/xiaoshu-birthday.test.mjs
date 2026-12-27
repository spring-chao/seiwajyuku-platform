import test from "node:test";
import assert from "node:assert/strict";
import { respond } from "../src/utils/xiaoshu-agent.mjs";

function scenario() {
  const calls = [];
  const units = [
    { id: "ks", name: "昆山分中心", unit_type: "REGIONAL_CENTER" },
    { id: "cl", name: "示例一班", unit_type: "CLASS", parent_id: "ks" }
  ];
  const rows = Array.from({ length: 8 }, (_, i) => ({
    due_date: "2026-12-31",
    member_id: i + 1,
    name: "样例" + i,
    org_unit_id: i === 0 ? "ks" : "other",
    class_org_unit_id: i === 0 ? "cl" : null,
    org_name: i === 0 ? "昆山分中心" : "其他中心",
    class_name: i === 0 ? "示例一班" : "",
    birthday: "12-31",
    birthday_lunar_label: "不展示",
    mobile: "不展示"
  }));
  rows.push(
    { ...rows[0] },
    {
      ...rows[0],
      member_id: 20,
      due_date: "2027-01-01",
      name: "次日样例",
      birthday: "01-01"
    },
    {
      ...rows[0],
      member_id: 21,
      due_date: "2026-12-01",
      name: "月初样例",
      birthday: "12-01"
    }
  );
  const prefs = {};
  const tools = {
    can: () => true,
    today: "2026-12-31",
    catalog: async () => ({ units }),
    memory: async () => ({ read: () => prefs }),
    async birthdays(year, month) {
      const period = year + "-" + String(month).padStart(2, "0");
      calls.push(period);
      return {
        period,
        birthday_members: rows.filter(r => r.due_date.startsWith(period))
      };
    }
  };
  const ask = (q, previous) =>
    respond(q, {
      tools,
      previous,
      actions: [],
      load: () => assert.fail("no FAQ")
    });
  return { ask, tools, units, calls, prefs };
}
test("birthday question and shortcut use only authorized calendar dates, paginate unique people and discard raw details", async () => {
  const { ask, calls } = scenario();
  assert.ok((await ask("运营统计")).follow.includes("今天生日有哪些"));
  const reply = await ask("今天生日有哪些");
  assert.deepEqual(calls, ["2026-12"]);
  assert.match(
    reply.text,
    /今天（12-31）有 8 位.*\n样例0（昆山分中心 · 示例一班）/
  );
  assert.doesNotMatch(
    JSON.stringify(reply),
    /月初|次日|样例6|不展示|member_id/
  );
  assert.doesNotMatch(JSON.stringify(reply.birthdayContext), /样例/);
  assert.match((await ask("下一页", reply)).text, /样例7/);
  for (const q of [
    "今天谁过生日？",
    "今天生日名单",
    "帮我查一下今天有哪些学长过生日",
    "今日寿星",
    "今天有谁生日",
    "今天是哪些人的生日"
  ]) {
    assert.match((await ask(q)).text, /有 8 位/, q);
  }
  const count = await ask("今天有几位学长过生日");
  assert.doesNotMatch(count.text, /样例/);
  assert.match((await ask("查看名单", count)).text, /样例0/);
});
test("relative birthday follow-up respects year, week, zero, selected org and preferred scope", async () => {
  const { ask, units, calls, prefs } = scenario();
  const today = await ask("昆山分中心今天谁过生日");
  assert.match(today.text, /1 位/);
  assert.match((await ask("明天呢？", today)).text, /01-01.*\n次日样例/);
  assert.deepEqual(calls, ["2026-12", "2027-01"]);
  assert.match((await ask("本周呢？", today)).text, /2 位/);
  assert.match((await ask("后天谁过生日")).text, /没有查到/);
  assert.match((await ask("12月1日谁生日")).text, /月初样例/);
  assert.match((await ask("本月生日名单")).text, /9 位/);
  prefs.org = "cl";
  assert.match((await ask("今天生日有哪些")).text, /1 位/);
  assert.match((await ask("当前授权范围今天生日有哪些")).text, /8 位/);
  units.length = 0;
  assert.match((await ask("今天生日有哪些")).text, /没有扩大/);
});
test("never search externally, infer zero on error, contact people or show names without permission", async () => {
  const { ask, calls, tools } = scenario();
  for (const q of [
    "联网查 今天谁生日",
    "今天生日的手机号",
    "今天生日有哪些，帮我发送祝福",
    "2月30日谁过生日",
    "昨天和今天谁生日",
    "给我生日名单和联系方式",
    "未知分中心今天谁生日"
  ]) {
    const r = await ask(q);
    assert.ok(!r.search);
    assert.doesNotMatch(r.text, /样例/);
  }
  tools.can = () => false;
  assert.match((await ask("今天生日有哪些")).text, /权限/);
  assert.deepEqual(calls, []);
  tools.can = () => true;
  tools.birthdays = async () => ({ period: "2021-05", birthday_members: [] });
  assert.match((await ask("今天生日有哪些")).text, /无法核实/);
  tools.birthdays = async () => {
    throw Error();
  };
  assert.match((await ask("今天生日有哪些")).text, /无法核实/);
});
