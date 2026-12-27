import assert from "node:assert/strict";
import test from "node:test";
import { answer, menuActions } from "../src/utils/xiaoshu.mjs";

const tree = [{ children: [
  { path: "/operations/knowledge", meta: { title: "知识库管理中心", auths: ["knowledge:edit"] } },
  { path: "/operations/dashboard", meta: { title: "行动总览" } },
  { path: "/operations/private", meta: { title: "隐藏", showLink: false } },
  { path: "https://example.invalid", meta: { title: "外链" } }
] }];
test("assistant only offers visible, authorized local routes and never executes a workflow", async () => {
  const allowed = menuActions(tree, ["knowledge:edit"]);
  const limited = menuActions(tree, []);
  assert.equal(allowed.length, 2);
  assert.equal(limited.length, 1);
  assert.equal((await answer("知识库在哪里", limited)).path, undefined);
  assert.equal((await answer("上传资料", allowed)).path, "/operations/knowledge");
  assert.match((await answer("这页怎么用", allowed, allowed[0])).text, /下载审核/);
  assert.match((await answer("名单和手机号", allowed)).text, /业务页面/);
});
test("static public GET resources only, no raw prompt or private articles", async () => {
  const paths = [];
  const ask = q => answer(q, [], null, async path => {
    paths.push(path);
    return {
      entries: ["operator","public"].map(audience => ({ audience, question: "怎么签到", answer: audience, follow: [], aliases: [] })),
      options: [{name: "示例塾", price: "示例标准"}], mime:"image/png", image:"YWJj"
    };
  });
  assert.equal((await ask("现场怎么签到")).text.includes("operator"), false);
  assert.equal((await ask("怎么签到")).text, "public");
  assert.match((await ask("入塾费用多少")).text, /示例标准/);
  assert.match((await ask("发我申请码")).image,/^data:image\/png/);
  assert.deepEqual(paths, ["public","public","enrollment","enrollment/code"]);
});
