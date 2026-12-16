import { http } from "@/utils/http";

export type LearningPlan = {
  id: number;
  plan_key: string;
  plan_name: string;
  version_label: string;
  duration_cycles: number;
  status: "DRAFT" | "PUBLISHED" | "RETIRED" | "ARCHIVED";
  source_name?: string | null;
  cohort_tracks: { cohort_month: number | null; cycles: unknown[] }[];
};

export type LearningPlanBinding = {
  id: number;
  plan_version_id: number;
  plan_key: string;
  plan_name: string;
  version_label: string;
  cohort_month: number | null;
  started_at: string | null;
  status: "ACTIVE" | "COMPLETED" | "ENDED";
  duration_cycles: number;
  learning_round: number;
  start_cycle_index: number;
  ended_at: string | null;
  ended_reason: string | null;
  previous_binding_id: number | null;
  transition_type: "INITIAL" | "RESTART" | "RESUME" | "PLAN_SWITCH" | "CORRECTION";
  plan_status?: "DRAFT" | "PUBLISHED" | "RETIRED" | "ARCHIVED" | null;
  cycle_summary?: {
    materialized_cycles: number;
    completed_through_cycle: number;
    open_cycle_index: number | null;
  };
  is_current?: boolean;
};

export type LearningPlanHealthIssue = {
  class_org_unit_id: string;
  class_name: string;
  unit_code?: string | null;
  issue_type: string;
  severity: "BLOCKER";
  current_data: Record<string, unknown>;
  suggested_action: string;
};

export type LearningPlanHealthClass = {
  center_id?: string | null;
  center_name?: string | null;
  class_org_unit_id: string;
  unit_code: string;
  class_name: string;
  binding: LearningPlanBinding | null;
  plan_status: LearningPlanBinding["plan_status"];
  current_cycle: {
    learning_cycle_index: number;
    plan_cycle_id: number;
    cycle_status: string;
    class_meeting_status: string;
    group_meeting_policy: string;
    opened_at?: string | null;
    planned_class_meeting_at?: string | null;
  } | null;
  runtime_status: string;
  business_expectation: {
    class_name: string | null;
    learning_plan_scope?: "IN_SCOPE" | "OUT_OF_SCOPE";
    binding_requirement?: "REQUIRED" | "NOT_REQUIRED";
    expected_plan_version: string | null;
    expected_cohort_month: number | null;
    expected_current_cycle: number | null;
    baseline_as_of?: string | null;
    baseline_current_cycle?: number | null;
    expected_as_of?: string | null;
    meeting_status: string | null;
    group_meeting_policy: string | null;
    expected_runtime_status: string | null;
    evidence_source: string | null;
    confidence: string | null;
    adjustment_reason: string | null;
    migration_status: string | null;
    candidate_org_unit_ids?: string[];
    id_resolution_note?: string | null;
  } | null;
  business_expectation_resolution?: {
    mode: "BASELINE" | "EXPLICIT_CONFIRMATION";
    action?: string;
    confirmed_at?: string | null;
    reason?: string | null;
  } | null;
  group_count: number;
  volunteer_permission: "PASS" | "BLOCKED" | "NOT_APPLICABLE";
  status: "READY" | "BLOCKED" | "NOT_APPLICABLE";
  issues: LearningPlanHealthIssue[];
};

export type LearningPlanHealth = {
  monthly_refresh?: { enabled: boolean; timezone: string };
  generated_at: string;
  scope: string;
  assessment: "GO" | "NO-GO";
  summary: Record<string, number | string>;
  classes: LearningPlanHealthClass[];
  issues: LearningPlanHealthIssue[];
};

export type LearningPlanHistory = {
  class_org_unit_id: string;
  current_binding: LearningPlanBinding | null;
  bindings: LearningPlanBinding[];
  events: {
    action: string;
    resource_id?: string | null;
    purpose?: string | null;
    result?: string | null;
    before?: unknown;
    after?: unknown;
    created_at: string;
  }[];
  history_preserved: boolean;
};

export const getLearningPlans = () =>
  http.request<{ success: boolean; data: LearningPlan[] }>(
    "get",
    "/api/v1/learning-plans"
  );

export const getLearningPlanHealth = (
  classOrgUnitId?: string,
  options?: { cacheBust?: boolean }
) => {
  const params = {
    ...(classOrgUnitId ? { class_org_unit_id: classOrgUnitId } : {}),
    ...(options?.cacheBust ? { _refresh: Date.now() } : {})
  };
  return http.request<{ success: boolean; data: LearningPlanHealth }>(
    "get",
    "/api/v1/classes/learning-plan-health",
    { params: Object.keys(params).length ? params : undefined }
  );
};

export const getLearningPlanRecommendation = (startedAt: string) =>
  http.request<{ success: boolean; data: {
    plan_version_id: number;
    plan_name: string;
    version_label: string;
    cohort_month: number;
    start_cycle_index: number;
    started_at: string;
  } }>("get", "/api/v1/learning-plans/recommendation", {
    params: { started_at: startedAt }
  });

export const getLearningPlanHistory = (classOrgUnitId: string) =>
  http.request<{ success: boolean; data: LearningPlanHistory }>(
    "get",
    `/api/v1/classes/${encodeURIComponent(classOrgUnitId)}/learning-plan-history`
  );

export type TeachingGoalImportPreview = {
  preview_id: string;
  members: number;
  writes: number;
  unchanged: number;
  errors: string[];
  error_count: number;
};

export const importClassTeachingGoals = (classId: string, data: FormData) =>
  http.request<{ success: boolean; data: TeachingGoalImportPreview }>(
    "post", `/api/v1/classes/${encodeURIComponent(classId)}/teaching-goals/import`,
    { data, headers: { "Content-Type": "multipart/form-data" } }
  );

export type AnnualGoalRow = {
  center_id: string;
  center_name: string;
  class_id?: string;
  class_name?: string;
  months: (number | null)[];
  annual_rate: number | null;
  yes: number;
  possible: number;
};

export const getAnnualGoals = (year: number) =>
  http.request<{ data: { classes: AnnualGoalRow[]; centers: AnnualGoalRow[] } }>(
    "get", "/api/v1/teaching-goals/annual", { params: { year }, timeout: 60000 }
  );

export const exportAnnualGoals = (year: number) =>
  http.request<Blob>("get", "/api/v1/teaching-goals/annual/export",
    { params: { year }, responseType: "blob", timeout: 60000 });

export const exportClassTeachingGoals = (classId: string, includeMembers = false) =>
  http.request<Blob>("get", `/api/v1/classes/${encodeURIComponent(classId)}/teaching-goals/export`,
    { params: { include_members: includeMembers }, responseType: "blob", timeout: 60000 });

type GoalSummary = {
  name: string;
  members: number;
  yes: number;
  no: number;
  unanswered: number;
  achievement_rate: number | null;
  response_rate: number | null;
};

export const getClassTeachingGoals = (classId: string) =>
  http.request<{ success: boolean; data: {
    roster_count: number;
    class_name: string;
    summary: GoalSummary;
    groups: GoalSummary[];
    items: {
      code: string;
      stage: number;
      question: string;
      yes: number;
      no: number;
      unanswered: number;
      achievement_rate: number | null;
      response_rate: number | null;
    }[];
  } }>("get", `/api/v1/classes/${encodeURIComponent(classId)}/teaching-goals`);

export const bindLearningPlan = (
  classOrgUnitId: string,
  data: {
    plan_version_id: number;
    cohort_month: number | null;
    started_at?: string;
    start_cycle_index: number;
  }
) =>
  http.request<{ success: boolean; data: unknown }>(
    "post",
    `/api/v1/classes/${encodeURIComponent(classOrgUnitId)}/learning-plan-binding`,
    { data }
  );

export const resumeLearningPlan = (
  classOrgUnitId: string,
  data: {
    plan_version_id: number;
    cohort_month: number | null;
    started_at: string;
    start_cycle_index: number;
    reason: string;
  }
) =>
  http.request<{ success: boolean; data: unknown }>(
    "post",
    `/api/v1/classes/${encodeURIComponent(classOrgUnitId)}/learning-plan-resume`,
    { data }
  );

export const restartLearningPlan = (
  classOrgUnitId: string,
  data: {
    plan_version_id: number;
    cohort_month: number;
    started_at: string;
    reason: string;
  }
) =>
  http.request<{ success: boolean; data: unknown }>(
    "post",
    `/api/v1/classes/${encodeURIComponent(classOrgUnitId)}/learning-plan-restart`,
    { data }
  );

export const correctLearningPlan = (
  classOrgUnitId: string,
  data: {
    plan_version_id: number;
    cohort_month: number | null;
    learning_cycle_index: number;
    reason: string;
  }
) =>
  http.request<{ success: boolean; data: unknown }>(
    "post",
    `/api/v1/classes/${encodeURIComponent(classOrgUnitId)}/learning-plan-correction`,
    { data }
  );
