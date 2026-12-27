import test from "node:test";
import assert from "node:assert/strict";
import { answer } from "../src/utils/xiaoshu.mjs";

const units = [
  { id: "sz", name: "苏州塾", unit_type: "ROOT" },
  {
    id: "ks",
    parent_id: "sz",
    name: "昆山分中心",
    unit_type: "REGIONAL_CENTER"
  },
  {
    id: "yq",
    parent_id: "sz",
    name: "园区分中心",
    unit_type: "REGIONAL_CENTER"
  },
  { id: "c1", parent_id: "ks", name: "示例一班", unit_type: "CLASS" },
  { id: "c2", parent_id: "yq", name: "示例一班", unit_type: "CLASS" },
  { id: "g1", parent_id: "c1", name: "示例小组", unit_type: "GROUP" }
];
function fixture(visible = units) {
  const calls = [];
  const access = {
    catalog: async () => ({ units: visible }),
    count: async params => {
      calls.push(params);
      return params.status === "SUSPENDED" ? 0 : 27;
    }
  };
  const ask = (input, prev) =>
    answer(
      input,
      [{ path: "/operations/members", title: "学员管理" }],
      null,
      () => assert.fail("must not consult the public FAQ for a member count"),
      access,
      prev?.countContext
    );
  return { ask, calls, access };
}
test("spoken questions select a visible catalog id only; follow-ups change status and unit", async () => {
  const { ask, calls } = fixture();
  for (const q of [
    "帮我查一下昆山分中心在册多少人",
    "能帮我查一下昆山分中心在册是多少人吗",
    "小塾请帮我查下昆山分中心在册学员总数",
    "请问昆山现在有多少位学长？",
    "小塾，昆山中心在册人数是多少？",
    "苏州塾昆山分中心有多少人在册？"
  ]) {
    const result = await ask(q);
    assert.match(result.text, /昆山分中心.*在册学员 27 人/);
    assert.deepEqual(calls.at(-1), {
      management_org_unit_id: "ks",
      status: "ACTIVE"
    });
    assert.match(result.source, /授权范围/);
  }
  const first = await ask("昆山分中心在册几人");
  const inactive = await ask("流失呢？", first);
  assert.deepEqual(calls.at(-1), {
    management_org_unit_id: "ks",
    status: "INACTIVE"
  });
  const next = await ask("那园区呢？", inactive);
  assert.deepEqual(calls.at(-1), {
    management_org_unit_id: "yq",
    status: "INACTIVE"
  });
  const zero = await ask("暂停呢？", next);
  assert.match(zero.text, /园区分中心.*暂停学员 0 人/);
  await ask("全部状态呢？", zero);
  assert.deepEqual(calls.at(-1), {
    management_org_unit_id: "yq",
    status: "ALL"
  });
  await ask("当前授权范围在册多少人？", zero);
  assert.deepEqual(calls.at(-1), { status: "ACTIVE" });
});
test("missing, ambiguous, mixed or historical scope never falls back to a broader count", async () => {
  const { ask, calls } = fixture();
  for (const q of [
    "未知分中心在册多少人",
    "昆山和园区分中心在册多少人",
    "去年昆山在册人数",
    "这个班有多少人",
    "昆山分中心流失和暂停多少人",
    "昆山分中心有几人签到"
  ]) {
    const result = await ask(q);
    assert.equal(result.countContext, undefined);
    assert.doesNotMatch(result.text, /学员 \d+ 人/);
  }
  const choices = await ask("示例一班在册多少人");
  assert.equal(choices.follow.length, 2);
  assert.equal(calls.length, 0);
  await ask(choices.follow[0]);
  assert.deepEqual(calls.at(-1), { class_org_unit_id: "c1", status: "ACTIVE" });
  await ask("示例小组几人");
  assert.deepEqual(calls.at(-1), { group_org_unit_id: "g1", status: "ACTIVE" });
  await ask("苏州塾的在册人数");
  assert.deepEqual(calls.at(-1), { shuku_org_unit_id: "sz", status: "ACTIVE" });
  const menu = await ask("按分中心查人数");
  await ask(menu.follow[1]);
  assert.deepEqual(calls.at(-1), {
    management_org_unit_id: "yq",
    status: "ACTIVE"
  });
});
test("denied, revoked, failed or missing counts do not reveal results or become zero", async () => {
  const { ask, access, calls } = fixture();
  const q = "昆山分中心在册多少人";
  assert.match((await answer(q, [], null, null, access)).text, /权限/);
  assert.equal(calls.length, 0);
  const prior = await ask(q);
  assert.match((await fixture([]).ask("流失呢？", prior)).text, /授权范围/);
  access.count = async () => {
    throw { response: { status: 403 } };
  };
  assert.match((await ask(q)).text, /权限/);
  for (const n of [null, -1, undefined, "0", 1.5]) {
    access.count = async () => n;
    assert.match((await ask(q)).text, /暂时无法/);
  }
  assert.match((await ask("昆山分中心在册人数和手机名单")).text, /个人资料/);
});
