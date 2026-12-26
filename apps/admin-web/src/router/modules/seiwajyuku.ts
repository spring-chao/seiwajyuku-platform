const Layout = () => import("@/layout/index.vue");

export default [
  {
    path: "/operations",
    name: "Operations",
    component: Layout,
    redirect: "/operations/dashboard",
    meta: {
      icon: "ep/data-analysis",
      title: "今日行动",
      rank: 2
    },
    children: [
      {
        path: "/operations/dashboard",
        name: "MpDashboard",
        component: () => import("@/views/seiwajyuku/dashboard.vue"),
        meta: {
          title: "行动总览",
          icon: "ep/trend-charts"
        }
      },
      {
        path: "/operations/followups",
        name: "FollowupTasks",
        component: () => import("@/views/seiwajyuku/followups.vue"),
        meta: {
          title: "关怀跟进",
          icon: "ep/phone",
          auths: ["followups:manage"]
        }
      },
      {
        path: "/operations/renewals",
        name: "RenewalOperations",
        component: () => import("@/views/seiwajyuku/renewals.vue"),
        meta: {
          title: "续费运营",
          icon: "ep/refresh-right",
          auths: ["renewals:read"]
        }
      }
    ]
  },
  {
    path: "/member-operations",
    name: "MemberOperations",
    component: Layout,
    redirect: "/operations/members",
    meta: {
      icon: "ep/user-filled",
      title: "学员",
      rank: 1
    },
    children: [
      {
        path: "/operations/members",
        name: "MemberManagement",
        component: () => import("@/views/seiwajyuku/members.vue"),
        meta: {
          title: "学员管理",
          icon: "ep/user",
          auths: ["members:read"]
        }
      },
      {
        path: "/operations/enrollment-applications",
        name: "EnrollmentApplications",
        component: () =>
          import("@/views/seiwajyuku/enrollment-applications.vue"),
        meta: {
          title: "待入塾申请",
          icon: "ep/document-checked",
          auths: ["enrollment:read"]
        }
      }
    ]
  },
  {
    path: "/activity-management",
    name: "ActivityManagement",
    component: Layout,
    redirect: "/operations/activities",
    meta: {
      icon: "ep/calendar",
      title: "活动与学习",
      rank: 3
    },
    children: [
      {
        path: "/operations/learning-resources",
        name: "LearningResources",
        component: () => import("@/views/seiwajyuku/learning-resources.vue"),
        meta: {
          title: "盛和塾学习资源中心",
          icon: "ep/reading",
          auths: ["plans:read"]
        }
      },
      {
        path: "/operations/reflections",
        name: "ReflectionLibrary",
        component: () => import("@/views/seiwajyuku/reflections.vue"),
        meta: {
          title: "优秀检视集",
          icon: "ep/collection",
          auths: ["plans:credit_activity_fact_manage"]
        }
      },
      {
        path: "/operations/learning-plan-review",
        name: "LearningPlanReview",
        component: () => import("@/views/seiwajyuku/learning-plan-review.vue"),
        meta: {
          title: "三年学习计划审核",
          icon: "ep/list-check",
          auths: ["plans:credit_rules_manage"]
        }
      },
      {
        path: "/operations/checkin-management",
        name: "CheckinManagement",
        redirect: "/operations/activities",
        meta: {
          title: "活动与签到",
          showLink: false
        }
      },
      {
        path: "/operations/activities",
        name: "ActivityAdmin",
        component: () => import("@/views/seiwajyuku/attendance-workbench.vue"),
        meta: {
          title: "活动与签到",
          icon: "ep/calendar",
          showParent: true,
          auths: ["members:read", "attendance:view"]
        }
      },
      {
        path: "/operations/study-meetings",
        name: "StudyMeetings",
        component: () => import("@/views/seiwajyuku/study-meetings.vue"),
        meta: {
          title: "小组学习会",
          icon: "ep/notebook",
          auths: ["plans:read"]
        }
      },
      {
        path: "/operations/learning-credit-settlements",
        name: "LearningCreditSettlements",
        component: () =>
          import("@/views/seiwajyuku/learning-credit-settlements.vue"),
        meta: {
          title: "学分结算工作台",
          icon: "ep/coin",
          auths: ["plans:credit_settlement_manage", "plans:credit_opening_manage"]
        }
      }
    ]
  },
  {
    path: "/data-management",
    name: "DataManagement",
    component: Layout,
    redirect: "/operations/data-overview",
    meta: {
      icon: "ep/pie-chart",
      title: "数据",
      rank: 4
    },
    children: [
      {
        path: "/operations/data-overview",
        name: "OperationsDataOverview",
        component: () => import("@/views/seiwajyuku/data-overview.vue"),
        meta: {
          title: "数据概览",
          icon: "ep/data-analysis",
          auths: ["plans:read"]
        }
      },
      {
        path: "/operations/mp-entry",
        name: "MpEntry",
        component: () => import("@/views/seiwajyuku/mp-entry.vue"),
        meta: {
          title: "经营数据",
          icon: "ep/edit-pen",
          showParent: true,
          auths: ["plans:read"]
        }
      }
    ]
  },
  {
    path: "/system-settings",
    name: "SystemSettings",
    component: Layout,
    redirect: "/operations/staff-management",
    meta: {
      icon: "ep/setting",
      title: "管理员设置",
      rank: 5
    },
    children: [
      {
        path: "/operations/knowledge",
        name: "KnowledgeCenter",
        component: () => import("@/views/seiwajyuku/knowledge.vue"),
        meta: {
          title: "知识库管理中心",
          icon: "ep/reading",
          auths: ["knowledge:edit"]
        }
      },
      {
        path: "/operations/credit-readiness",
        name: "CreditReadiness",
        component: () => import("@/views/seiwajyuku/credit-readiness.vue"),
        meta: {
          title: "学分上线准备",
          icon: "ep/coin",
          auths: ["plans:production_rule_reconciliation_apply"]
        }
      },
      {
        path: "/operations/class-learning-plans",
        name: "ClassLearningPlanManagement",
        component: () =>
          import("@/views/seiwajyuku/class-learning-plan-management.vue"),
        meta: {
          title: "班级学习计划",
          icon: "ep/setting",
          auths: ["plans:period_write"]
        }
      },
      {
        path: "/operations/learning-plan-group-meetings",
        name: "LearningPlanGroupMeetings",
        component: () =>
          import("@/views/seiwajyuku/learning-plan-group-meetings.vue"),
        meta: {
          title: "学习计划配置",
          icon: "ep/reading",
          auths: ["plans:credit_rules_manage"]
        }
      },

      {
        path: "/operations/staff-management",
        name: "StaffManagement",
        component: () => import("@/views/seiwajyuku/staff-management.vue"),
        meta: {
          title: "专职人员管理",
          icon: "ep/user-filled",
          showParent: true,
          auths: ["staff:manage", "iam:manage"]
        }
      },
      {
        path: "/operations/account-management",
        name: "AccountManagement",
        component: () => import("@/views/seiwajyuku/account-management.vue"),
        meta: {
          title: "账号管理",
          icon: "ep/user-filled",
          showLink: false,
          auths: ["iam:manage"]
        }
      },
      {
        path: "/operations/identity-admin",
        name: "IdentityAdmin",
        component: () => import("@/views/seiwajyuku/identity-admin.vue"),
        meta: {
          title: "身份与任职",
          icon: "ep/key",
          showParent: true,
          showLink: false,
          auths: ["iam:manage"]
        }
      },
      {
        path: "/operations/volunteer-management",
        name: "VolunteerManagement",
        component: () => import("@/views/seiwajyuku/volunteer-management.vue"),
        meta: {
          title: "志工任职管理",
          icon: "ep/connection",
          showParent: true,
          auths: ["members:detail_view"]
        }
      },
      {
        path: "/operations/organization-management",
        name: "OrganizationManagement",
        component: () =>
          import("@/views/seiwajyuku/organization-management.vue"),
        meta: {
          title: "班级与小组管理",
          icon: "ep/office-building",
          auths: ["org:manage"]
        }
      }
    ]
  }
] satisfies RouteConfigsTable[];
