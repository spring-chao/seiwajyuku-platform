import test from "node:test";
import assert from "node:assert/strict";
import { operationRequest } from "../src/utils/xiaoshu-operations.mjs";

test("only an explicit command auto-reviews, never a question or navigation", () => {
  assert.deepEqual(operationRequest("自动初审入塾申请"), {
    text: "自动初审入塾申请"
  });
  for (const q of [
    "自动初审入塾申请吗",
    "怎样自动初审入塾申请",
    "待审核的入塾申请有多少",
    "打开待入塾申请",
    "确认办理",
    "明天的回访有哪些"
  ])
    assert.equal(operationRequest(q), null);
});

test("route edits to staff actions and confirm only the pending change", () => {
  const pending = { proof: "example", code: "012345" };
  for (const q of [
    "给张三创建回访任务，明天10点",
    "把张三调到示例一班二组",
    "记录张三未接通，下次明天15点",
    "把张三的下次跟进时间改到明天11点",
    "测试通知"
  ])
    assert.deepEqual(operationRequest(q, pending), { text: q });
  assert.deepEqual(operationRequest("确认", pending), {
    text: "确认办理",
    ...pending
  });
  assert.deepEqual(operationRequest("取消办理", pending), {
    text: "取消办理",
    ...pending
  });
});
