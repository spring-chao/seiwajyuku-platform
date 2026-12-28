import { concepts } from "./xiaoshu-concepts.mjs";
// No model key, platform credentials, referrer, page text or history is passed to a search provider.
const trigger =
  /^(?:请|帮我|请帮我|小塾[，,]?)?(?:联网(?:查询|搜索|搜一下|查一下|搜|查)?|上网(?:查询|搜索|搜一下|查一下|搜|查)|网上(?:搜一下|查一下|查查|搜索)|搜一下|搜索)[\s：:]*/;
const internal =
  /待办|专职|志工|学习会|填报|待审|入账|检视集|生日|寿星|分中心|指导团|学长|学员|名单|在册|塾|班级|小组|签到|出勤|学分|个人|会员|手机号|姓名|电话|地址|单位名称|邮箱|身份|证件|账号|密码|验证码|令牌|密钥|内网|内部|财务|关怀|续费|运营数据|经营数据|客户名单|记忆|我的|我们|通讯录|跟进|微信|身份证|台账|本班|住址|隐私|[一二三四五六七八九十0-9]班/i;
export function publicKeyword(value) {
  const keyword = value.trim().replace(/\s+/g, " ");
  if (
    internal.test(keyword) ||
    !/^[\p{Script=Han}a-zA-Z0-9 +\-·]{2,48}$/u.test(keyword) ||
    /(?:\d[\s-]*){5}/.test(keyword) ||
    !/[a-zA-Z\p{Script=Han}]/u.test(keyword)
  )
    return "";
  return keyword;
}
export function searchRequest(input) {
  if (!trigger.test(input)) return;
  const value = input
    .replace(trigger, "")
    .replace(/[。？！?!]+$/, "")
    .replace(/^(?:什么是|介绍一下)/, "")
    .replace(/是什么$/, "")
    .trim();
  if (!value)
    return {
      text: "输入“联网查”加公开关键词。确认后再进行检索。",
      follow: ["联网查 PDCA", "联网查 精益管理"]
    };
  const keyword = publicKeyword(value);
  if (!keyword)
    return {
      text: "没有向外部发送信息。请只输入公开主题，例如“联网查 精益管理”。内部业务请直接在这里问。"
    };
  return {
    source: "联网前确认",
    text:
      "只将「" +
      keyword +
      "」发给中文维基百科和 Crossref 检索公开资料。请确认不含姓名或内部资料。点下方按钮才会联网。",
    search: keyword
  };
}

const clean = text =>
  String(text || "")
    .replace(/<[^>]*>/g, "")
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, "&")
    .replace(/\s+/g, " ")
    .trim();
export async function searchPublic(keyword, signal, send = fetch) {
  if (!keyword || publicKeyword(keyword) !== keyword)
    throw Error("invalid keyword");
  const q = encodeURIComponent(keyword);
  const wiki =
    "https://zh.wikipedia.org/w/rest.php/v1/search/page?q=" + q + "&limit=4";
  const papers =
    "https://api.crossref.org/works?query.title=" +
    q +
    "&rows=3&select=title,DOI,published";
  async function get(url) {
    const res = await send(url, {
      method: "GET",
      credentials: "omit",
      referrerPolicy: "no-referrer",
      redirect: "error",
      cache: "no-store",
      signal
    });
    if (!res.ok) throw Error("unavailable");
    return res.json();
  }
  const results = await Promise.allSettled([
    get(wiki).then(r =>
      r.pages
        .filter(p => Number.isSafeInteger(p.id) && p.id > 0 && p.title)
        .slice(0, 4)
        .map(p => ({
          title: clean(p.title).slice(0, 80),
          source: "中文维基百科",
          url: "https://zh.wikipedia.org/?curid=" + p.id,
          excerpt: clean(p.excerpt || p.description).slice(0, 156)
        }))
    ),
    get(papers).then(r =>
      r.message.items
        .filter(p => /^10\.\d{4,9}\/[^\s?#]+$/i.test(p.DOI) && p.title?.[0])
        .slice(0, 3)
        .map(p => ({
          title: clean(p.title[0]).slice(0, 120),
          source: "Crossref · 研究文献",
          url:
            "https://doi.org/" +
            p.DOI.split("/").map(encodeURIComponent).join("/"),
          excerpt: String(p.published?.["date-parts"]?.[0]?.[0] || "")
        }))
    )
  ]);
  const links = results.flatMap(r => (r.status === "fulfilled" ? r.value : []));
  const failed = results.filter(r => r.status === "rejected").length;
  return {
    source: "公开资料 · " + new Date().toLocaleDateString("zh-CN"),
    links,
    text: links.length
      ? "「" +
        keyword +
        "」的检索结果" +
        (failed ? "，部分来源暂不可用。" : "。")
      : failed
        ? "暂时无法从公开来源获取结果，请稍后再试。"
        : "未查到相关结果，请换一个公开关键词。",
    follow: concepts.includes(keyword.toUpperCase())
      ? ["讲讲" + keyword, "给我一个" + keyword + "案例"]
      : [],
    more: "https://cn.bing.com/search?q=" + q
  };
}
