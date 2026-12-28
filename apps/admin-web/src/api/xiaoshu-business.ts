import { http } from "@/utils/http";
import {
  getOperationsSnapshot,
  getAttendanceActivityRows,
  getLearningOrgManagement,
  getLearningPlanReview,
  getLearningPlanGroupMeetings
} from "@/api/seiwajyuku";
import { getLearningPlanHealth } from "@/api/learning-plan-management";
import { getSettlementBatches } from "@/api/learning-credits";
import { getCreditStorageReadiness } from "@/api/credit-readiness";
import { loadCenter, listFiles } from "@/api/knowledge";

// Expose functions, never an arbitrary URL, prompt or user-supplied filter object.
export function businessTools(active: () => boolean) {
  const check = () => {
    if (!active()) throw Error("stale session");
  };
  const read = async <T>(
    fetch: () => Promise<{ success?: boolean; data: T }>
  ) => {
    check();
    const r = await fetch();
    check();
    if (r.success === false || r.data == null) throw Error("missing data");
    return r.data;
  };
  const counters = (route: string, params?: Record<string, unknown>) =>
    read(() =>
      http.request<{ success: boolean; data: Record<string, unknown> }>(
        "get",
        "/api/v1/knowledge/business/" + route,
        { params }
      )
    );
  return {
    today: () => counters("today"),
    tasks: () => counters("followups"),
    renewal: () => counters("renewal"),
    enroll: (start?: string, end?: string) =>
      counters("enrollment", start ? { start, end } : undefined),
    staff: () => counters("staff"),
    volunteer: () => counters("volunteers"),
    report: (year: number, month: number) =>
      counters("reporting", { year, month }),
    meetings: (
      start: string,
      end: string,
      org?: { id: string; unit_type: string }
    ) =>
      counters("meetings", {
        start,
        end,
        ...(org
          ? { [org.unit_type === "CLASS" ? "class_id" : "center"]: org.id }
          : {})
      }),
    events: (start: string, end: string) =>
      read(() => getAttendanceActivityRows({ date_from: start, date_to: end })),
    calendar: async (year: number, month: number) => {
      const { period, class_meeting_schedule, courses, activities } =
        await read(() =>
          getOperationsSnapshot({ year, month, birthday_month: month })
        );
      return { period, class_meeting_schedule, courses, activities };
    },
    resources: (year: number, month: number) =>
      read(() =>
        http.request<{ data: unknown }>("get", "/api/v1/learning-resources", {
          params: { year, month }
        })
      ),
    reflections: () =>
      read(() =>
        http.request<{ data: { total: number } }>(
          "post",
          "/api/v1/reflections/search",
          {
            data: {
              region_id: "",
              class_id: "",
              year: "",
              keyword: "",
              page: 1,
              revisit: false
            }
          }
        )
      ),
    org: () => read(getLearningOrgManagement),
    knowledge: () => read(loadCenter),
    files: () => read(listFiles),
    settle: () => read(() => getSettlementBatches({ limit: 1 })),
    ready: () => read(getCreditStorageReadiness),
    health: () => read(() => getLearningPlanHealth()),
    review: () => read(getLearningPlanReview),
    config: () => read(getLearningPlanGroupMeetings)
  };
}
