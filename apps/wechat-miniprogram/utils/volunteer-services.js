function resolveVolunteerServices(data) {
  const serviceData = data || {};
  const roles = Array.isArray(serviceData.roles) ? serviceData.roles : [];
  return {
    roles,
    isVolunteer: Boolean(serviceData.is_volunteer || roles.length),
    canManageStudyMeeting: roles.some(item =>
      Array.isArray(item.capabilities) && item.capabilities.includes("STUDY_MEETING_MANAGE")
    ),
    canViewClassAttendance: !serviceData.needs_manual_review && roles.some(item =>
      Array.isArray(item.capabilities) && item.capabilities.includes("CLASS_ATTENDANCE_VIEW")
    ),
    canConfirmClassArrival: !serviceData.needs_manual_review && roles.some(item =>
      ["volunteer_class_counselor", "volunteer_deputy_class_teacher", "volunteer_class_monitor"].includes(item.position_key) &&
      item.scope_org_unit_id && Array.isArray(item.capabilities) &&
      item.capabilities.includes("CLASS_ATTENDANCE_VIEW")
    ),
    serviceAssignments: roles.map(item => ({
      key: `${item.position_key || item.position_name || "volunteer"}-${item.scope_org_unit_id || item.org_unit_id || "default"}`,
      positionName: item.position_name || "志工",
      scopeName: item.service_unit_name
        ? `${item.service_unit_name} · ${item.scope_name || "服务范围待确认"}`
        : (item.scope_name || "服务范围暂未记录"),
      capabilities: item.capabilities || []
    }))
  };
}

module.exports = { resolveVolunteerServices };
