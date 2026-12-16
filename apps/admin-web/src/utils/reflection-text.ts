import { unzipSync } from "fflate";

export function recognizeReflection(text: string) {
  const fields = new Map<string, string>();
  for (const item of text.matchAll(
    /[【\[]([^\]】\n]+)[】\]][ \t：:]*([^\n【\[]*)/g
  )) {
    fields.set(item[1].replace(/[\s：:]/g, ""), item[2].trim());
  }
  const date = (fields.get("分享时间") || fields.get("分享日期") || "").match(
    /(20\d\d)\D+(\d{1,2})\D+(\d{1,2})/
  );
  return {
    author: fields.get("分享人") || fields.get("分享者") || "",
    title:
      fields.get("文章名称") ||
      fields.get("分享题目") ||
      fields.get("书籍") ||
      "",
    shared_on: date
      ? [date[1], date[2].padStart(2, "0"), date[3].padStart(2, "0")].join("-")
      : ""
  };
}

// Only the main Word text part is inflated. Never send the container or its media.
export async function readReflection(file: File) {
  if (file.size > 10 * 1024 * 1024 || !/\.(txt|docx)$/i.test(file.name))
    throw Error("请选择 10 MB 以内的 TXT 或 DOCX 文档");
  const decoder = new TextDecoder("utf-8", { fatal: true });
  const bytes = new Uint8Array(await file.arrayBuffer());
  let text = "";
  try {
    if (/\.txt$/i.test(file.name)) {
      text = decoder.decode(bytes);
    } else {
      const key = "word/document.xml";
      const parts = unzipSync(bytes, {
        filter: part =>
          part.name === key && part.originalSize <= 4 * 1024 * 1024
      });
      if (!parts[key]) throw Error();
      const xml = decoder.decode(parts[key]);
      if (/<!DOCTYPE/i.test(xml)) throw Error();
      const doc = new DOMParser().parseFromString(xml, "application/xml");
      const ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
      if (
        doc.querySelector("parsererror") ||
        doc.documentElement.namespaceURI !== ns
      )
        throw Error();
      text = Array.from(doc.getElementsByTagNameNS(ns, "p"), p =>
        Array.from(p.getElementsByTagNameNS(ns, "*"), n => {
          if (n.localName === "t") return n.textContent;
          if (n.localName === "br") return "\n";
          if (n.localName === "tab") return "\t";
          return "";
        }).join("")
      ).join("\n");
    }
  } catch {
    throw Error("读取失败，请使用 UTF-8 文本或未加密的 DOCX，也可直接粘贴原文");
  }
  if (!text.trim() || text.includes("\0"))
    throw Error("文档中未找到可用文字，请粘贴检视原文");
  if (text.length > 30000) throw Error("原文超过 3 万字，请分篇收录");
  return text.trim();
}
