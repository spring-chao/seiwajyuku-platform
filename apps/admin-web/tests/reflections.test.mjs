import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import ts from "typescript";
import { unzipSync, zipSync, strToU8 } from "fflate";

const code = ts.transpileModule(
  readFileSync(
    new URL("../src/utils/reflection-text.ts", import.meta.url),
    "utf8"
  ),
  {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022
    }
  }
).outputText;
const utils = {};
new Function("exports", "require", code)(utils, () => ({ unzipSync }));
test("parse the credited author, not the group sender", () => {
  assert.deepEqual(
    utils.recognizeReflection(
      "群内转发人\n【分 享 人】甲\n【分享时间】2026-9-17\n【文章名称】《示例》"
    ),
    { author: "甲", shared_on: "2026-09-17", title: "《示例》" }
  );
});
test("text only, no image fallback", async () => {
  const file = (name, bytes) => ({
    name,
    size: bytes.length,
    arrayBuffer: async () => bytes
  });
  assert.equal(
    await utils.readReflection(file("a.txt", strToU8(" 文字 "))),
    "文字"
  );
  await assert.rejects(utils.readReflection(file("a.jpg", strToU8("image"))));
  await assert.rejects(
    utils.readReflection(
      file("a.docx", zipSync({ "word/media/image.png": strToU8("image") }))
    )
  );
  await assert.rejects(
    utils.readReflection(file("a.txt", strToU8("文".repeat(30001))))
  );
});
