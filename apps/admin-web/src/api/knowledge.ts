import { http } from "@/utils/http";

export type Article = {
  category: string;
  question: string;
  aliases: string[];
  answer: string;
  source: string;
};
export type Entry = {
  id: string;
  revision: number;
  status: "published" | "draft" | "pending" | "returned";
  author_id: number | null;
  live: Article | null;
  draft: Article | null;
  reason: string;
  updated_at: string;
};
export type Center = {
  items: Entry[];
  categories: string[];
  user_id: number;
  can_review: boolean;
  feedback: {
    question: string;
    feedback_id: string;
    channel: string;
    created_at: string;
  }[];
};
const base = "/api/v1/knowledge/";
export const loadCenter = () =>
  http.request<{ data: Center }>("get", base + "center");
export const saveDraft = (id: string, revision: number, article: Article) =>
  http.request("put", base + "draft/" + id, { data: { ...article, revision } });
export const decide = (
  row: Entry,
  action: "approve" | "reject" | "submit",
  reason = ""
) =>
  http.request("post", base + "review/" + row.id, {
    data: { revision: row.revision, action, reason }
  });
export const resolveFeedback = (id: string) =>
  http.request("post", base + "resolve/" + id);
