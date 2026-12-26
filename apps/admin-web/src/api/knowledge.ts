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
  admin_only: boolean;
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

export type Listing = {
  class_org_unit_id: string | null;
  study_year: number;
  study_month: number;
  meeting: "班会" | "小组学习会";
  material: "流程" | "讲义" | "PPT";
};
export type Archive = Partial<Listing> & {
  author_id: number;
  share_status: "blocked" | "private" | "pending" | "published";
  share_revision: number;
  class_name: string | null;
  file_id: string;
  filename: string;
  category: string;
  byte_size: number;
  created_at: string;
  entry_ids: string[];
  note: string;
};
export const listFiles = () =>
  http.request<{ data: Archive[] }>("get", base + "files");
export const archiveFile = (file: File) =>
  http.request<{ data: { duplicate: boolean; count: number; note: string } }>(
    "post",
    base + "files",
    {
      data: file,
      timeout: 30000,
      headers: {
        "Content-Type": "application/octet-stream",
        "X-Knowledge-Filename": encodeURIComponent(file.name)
      }
    }
  );
export const downloadFile = (id: string) =>
  http.request<Blob>("get", base + "files/" + id, { responseType: "blob" });
export const materialClasses = () =>
  http.request<{ data: { id: string; name: string }[] }>(
    "get",
    base + "material-classes"
  );
export const shareFile = (
  row: Archive,
  action: "submit" | "approve" | "reject" | "withdraw",
  listing?: Listing
) =>
  http.request("post", base + "files/" + row.file_id + "/share", {
    data: { revision: row.share_revision, action, listing }
  });
