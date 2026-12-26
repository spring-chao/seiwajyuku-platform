import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { apiSeed, catalog, generate, output } from "./build_service_knowledge.mjs";
import assistant from "../apps/wechat-miniprogram/utils/member-assistant.js";

test("published guide is current, explicit and free of operator entries", () => {
  const bundle = readFileSync(output, "utf8").replaceAll("\r\n", "\n");
  assert.equal(bundle, generate(catalog));
  assert.deepEqual(JSON.parse(readFileSync(apiSeed, "utf8")), catalog);
  for (const item of catalog.entries.filter(r => r.audience === "operator")) {
    for (const field of [item.question, item.answer, ...item.aliases]) assert.ok(!bundle.includes(field));
    assert.throws(() => generate({ version: 1, entries: [{ ...item, audience: "public" }] }));
  }
});

test("every public question and alias resolves locally to the shared sourced answer", async () => {
  for (const item of catalog.entries.filter(r => r.audience === "public")) {
    for (const q of [item.question, ...item.aliases]) {
      const question = "小塾，请问" + q;
      const intent = assistant.intentOf(question);
      assert.equal(intent, item.id, q);
      const reply = await assistant.resolveAnswer(intent, question, assert.fail, true);
      assert.equal(reply.text, item.answer);
      assert.equal(reply.source, item.source);
      if (reply.link) assert.ok(Object.hasOwn(assistant.links, reply.link));
      for (const follow of reply.follow) assert.notEqual(assistant.intentOf(follow), "unknown", follow);
    }
  }
});

test("offline browsing, suggestions and private questions never require login or call data APIs", async () => {
  const ask = q => assistant.resolveAnswer(assistant.intentOf(q), q, assert.fail, false);
  const menu = await ask("服务指南");
  assert.equal(menu.follow.length, 4);
  for (const topic of menu.follow) {
    const group = await ask(topic);
    assert.ok(group.follow.length > 0);
    for (const question of group.follow) assert.ok((await ask(question)).text);
  }
  assert.ok((await ask("知识库 学分")).follow.includes("学分怎么算？"));
  assert.match((await ask("知识库 运营办理")).text, /暂未找到/);
  assert.equal((await ask("学习视频在哪里看")).link, "bind");
  assert.equal(assistant.intentOf("我的学分"), "credits");
  assert.equal(assistant.intentOf("他人的学分"), "private");
});
