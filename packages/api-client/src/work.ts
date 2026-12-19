import type { ApiClient } from "./client";
import type { DataResponse, PagedResponse } from "./types";

// Projects, boards, tasks, automations, notifications and the audit log.
// Mirrors the schemas in app.projects / app.boards / app.tasks / app.workflow_engine /
// app.notifications / app.identity (audit logs) presentation layers.

export interface Workspace {
  id: string;
  org_id: string;
  name: string;
  slug: string;
  description: string;
  status: string;
}

export interface Project {
  id: string;
  workspace_id: string;
  org_id: string;
  name: string;
  description: string;
  status: string;
  visibility: string;
  archived_at: string | null;
}

export interface ProjectMember {
  id: string;
  project_id: string;
  user_id: string;
  role: string;
  status: string;
}

export interface ProjectWorkflow {
  id: string;
  project_id: string;
  name: string;
  statuses: string[];
  transitions: Record<string, string[]>;
}

export interface Board {
  id: string;
  project_id: string;
  name: string;
  description: string;
  status: string;
  swimlane_strategy?: string;
}

export interface BoardColumn {
  id: string;
  board_id: string;
  name: string;
  position: number;
  wip_limit: number | null;
  color: string;
  mapped_task_status: string | null;
  card_count: number;
}

export interface BoardCard {
  id: string;
  board_id: string;
  task_id: string;
  column_id: string | null;
  position: number;
  sprint_id?: string | null;
  swimlane_id?: string | null;
  estimate_type?: string | null;
  estimate_value?: number | null;
}

export interface Sprint {
  id: string;
  board_id: string;
  name: string;
  goal: string;
  status: "planned" | "active" | "completed" | "cancelled";
  start_date: string | null;
  end_date: string | null;
  capacity: number | null;
}

export interface SwimlaneGroup {
  key: string;
  label: string;
  card_ids: string[];
}

export interface Burndown {
  sprint_id: string;
  capacity: number | null;
  snapshots: { snapshot_date: string; remaining_points: number; remaining_hours: number }[];
  ideal_remaining_by_day: number[];
}

export interface TransitionGate {
  approval: { id: string; status: string; requested_by: string; decided_by: string | null; reason: string } | null;
  completed_checklist_item_ids: string[];
}

export interface ChecklistItem {
  id: string;
  transition_id: string;
  label: string;
  position: number;
}

export interface TransitionRule {
  id: string;
  transition_id: string;
  rule_type: string;
  config: Record<string, unknown>;
}

export interface Task {
  id: string;
  project_id: string;
  org_id: string;
  title: string;
  description: string;
  status: string;
  priority: string;
  parent_task_id: string | null;
  position: number;
  start_date: string | null;
  due_date: string | null;
  completion_date: string | null;
  is_archived: boolean;
  is_overdue: boolean;
}

export interface TaskAssignment {
  id: string;
  task_id: string;
  user_id: string;
  is_primary: boolean;
}

export interface TaskComment {
  id: string;
  task_id: string;
  author_user_id: string;
  body: string;
  created_at: string;
  edited_at: string | null;
  is_deleted: boolean;
}

export type TaskLinkKind = "order" | "ticket";

export interface TaskLink {
  id: string;
  task_id: string;
  kind: TaskLinkKind;
  target_id: string;
  /** e.g. "#3 Logo"; null if the target is gone or no longer visible to you. */
  title: string | null;
  created_at: string;
}

export interface LinkedTask {
  link_id: string;
  task_id: string;
  project_id: string;
  title: string;
  status: string;
  priority: string;
}

export interface Label {
  id: string;
  project_id: string;
  name: string;
  color: string;
}

export interface CommissionRule {
  user_id: string;
  kind: "percent" | "fixed";
  value: string;
  currency: string | null;
  updated_at: string;
}

export interface CommissionLine {
  order_id: string;
  order_number: number;
  title: string;
  amount: string;
  currency: string;
  commission_amount: string;
  commission_currency: string;
  /** When this payment or refund was recorded. */
  paid_at: string;
  /** This line is a refund: its commission is negative. */
  refunded: boolean;
  method?: string | null;
  order_amount?: string | null;
}

export interface CommissionStatement {
  user_id: string;
  lines: CommissionLine[];
  totals: Record<string, string>;
  sales: Record<string, string>;
  refunded: Record<string, string>;
  approved_at: string | null;
  approved_by_user_id: string | null;
  approved_totals: Record<string, string> | null;
  changed_since_approval: boolean;
}

/** GET /organizations/{org}/reports/monthly (owners and admins). Amounts are decimal strings. */
export interface MonthlyReport {
  month: string;
  tickets: { opened: number; closed: number; open_now: number };
  staff: {
    discord_user_id: string | null;
    user_id: string | null;
    closed: number;
    resolved: number;
    open_now: number;
    avg_hours_to_close: number | null;
  }[];
  /** Payments and refunds recorded in the month, per currency (voided ones left out). */
  revenue: { currency: string; payments: number; received: string; refunds: number; refunded: string; net: string }[];
  commissions: { user_id: string; totals: Record<string, string>; approved: boolean }[];
}

/** GET /organizations/{org}/customers: a Discord user who opened tickets or has orders. */
export interface Customer {
  discord_user_id: string;
  display_name: string | null;
  tickets: number;
  open_tickets: number;
  orders: number;
  /** Net paid per currency (payments minus refunds), decimal strings. */
  paid: Record<string, string>;
  first_seen_at: string | null;
  last_seen_at: string | null;
}

export interface StaffShift {
  id: string;
  user_id: string;
  weekday: number;
  start_time: string;
  end_time: string;
  /** The time zone the times are written in (the browser's when the shift was added). */
  timezone?: string;
}

export interface LeaveRequest {
  id: string;
  user_id: string;
  start_date: string;
  end_date: string;
  reason: string;
  status: "pending" | "approved" | "rejected" | "cancelled";
  created_at: string;
  decided_by_user_id: string | null;
  decided_at: string | null;
}

export interface Order {
  id: string;
  order_number: number;
  ticket_id: string | null;
  customer_discord_user_id: string | null;
  title: string;
  amount: string;
  currency: string;
  /** Follows the payments ledger; "partially_paid" when part of the price is in. */
  payment_status: "pending" | "partially_paid" | "received" | "refunded";
  fulfillment_status: "new" | "in_progress" | "delivered" | "cancelled";
  assignee_user_id: string | null;
  notes: string;
  created_by_user_id: string;
  created_at: string;
  updated_at: string;
  paid_at?: string | null;
  commission_user_id?: string | null;
  commission_amount?: string | null;
  commission_currency?: string | null;
  /** Received so far, after refunds. */
  amount_paid?: string;
}

export interface OpsStatus {
  bot_last_seen_at: string | null;
  /** null: no bot has contacted this organization yet. */
  bot_ok: boolean | null;
  replies_waiting: number;
  oldest_waiting_since: string | null;
  replies_failed_last_day: number;
  open_alerts: Record<string, string>;
  /** Unexpected server errors (500s) in this organization's requests in the last 24 hours. */
  server_errors_last_day: number;
}

/** A ticket handed over at shift end ("handed_over") or given to someone on shift ("assigned"). */
export interface TicketMove {
  ticket_id: string;
  ticket_number: number;
  kind: "handed_over" | "assigned";
  from_user_id: string | null;
  to_user_id: string;
}

export type PaymentKind = "payment" | "refund";
export const PAYMENT_METHODS = ["cash", "bank_transfer", "card", "wallet", "paypal", "crypto", "other"] as const;
export type PaymentMethod = (typeof PAYMENT_METHODS)[number];

/** One payment or refund recorded for an order (never edited; voided if it was a mistake). */
export interface OrderPayment {
  id: string;
  order_id: string;
  kind: PaymentKind;
  amount: string;
  currency: string;
  method: PaymentMethod;
  reference: string | null;
  recorded_by_user_id: string;
  recorded_at: string;
  /** Commission this entry added (or, negative, took back). */
  commission_amount: string | null;
  commission_currency: string | null;
  voided_at: string | null;
}

export interface OrderPaymentInput {
  kind: PaymentKind;
  amount: string;
  method: PaymentMethod;
  reference?: string | null;
}

export interface OrderInput {
  title: string;
  amount: string;
  currency: string;
  ticket_id?: string | null;
  assignee_user_id?: string | null;
  notes?: string;
}

export type OrderPatch = Partial<
  Pick<Order, "title" | "amount" | "currency" | "payment_status" | "fulfillment_status" | "notes" | "assignee_user_id" | "ticket_id">
>;

export const PAYMENT_STATUSES = ["pending", "received", "refunded"] as const;
export const FULFILLMENT_STATUSES = ["new", "in_progress", "delivered", "cancelled"] as const;

export interface Automation {
  id: string;
  project_id: string;
  name: string;
  description: string;
  status: string;
}

export interface AutomationState {
  id: string;
  workflow_id: string;
  name: string;
  position: number;
  is_initial: boolean;
  is_final: boolean;
}

export interface AutomationTransition {
  id: string;
  workflow_id: string;
  name: string;
  from_state_id: string;
  to_state_id: string;
  enabled: boolean;
}

export interface AutomationAction {
  id: string;
  transition_id: string;
  action_type: string;
  config: Record<string, unknown>;
}

export interface AutomationTaskState {
  id: string;
  workflow_id: string;
  task_id: string;
  current_state_id: string;
}

export interface AutomationRun {
  id: string;
  transition_id: string;
  from_state_id: string;
  to_state_id: string;
  actor_user_id: string;
  reason: string;
  occurred_at: string;
}

export interface Notification {
  id: string;
  channel: string;
  subject: string | null;
  body: string;
  status: string;
  created_at: string;
  read_at: string | null;
}

export interface AuditLogEntry {
  id: string;
  source: string;
  category: string;
  action: string;
  actor_user_id: string | null;
  resource_type: string;
  resource_id: string;
  ip_address: string | null;
  metadata: Record<string, unknown>;
  occurred_at: string;
}

/** The statuses the web app gives every project it creates: a simple Kanban flow where any
 *  status can move to any other (the API's built-in default only allows a strict sequence). */
export const SIMPLE_WORKFLOW_STATUSES = ["todo", "in_progress", "review", "done"] as const;

export const STATUS_LABELS: Record<string, string> = {
  backlog: "Backlog",
  todo: "To do",
  in_progress: "In progress",
  review: "Review",
  testing: "Testing",
  blocked: "Blocked",
  done: "Done",
  cancelled: "Cancelled",
};

export const PRIORITIES = ["low", "medium", "high", "critical"] as const;

async function data<T>(promise: Promise<DataResponse<T>>): Promise<T> {
  return (await promise).data;
}

export function createWorkApi(client: ApiClient) {
  const v1 = "/api/v1";
  return {
    // Workspaces and projects
    listWorkspaces: (orgId: string) => data(client.get<DataResponse<Workspace[]>>(`${v1}/organizations/${orgId}/workspaces`)),
    createWorkspace: (name: string, slug: string) =>
      data(client.post<DataResponse<Workspace>>(`${v1}/workspaces`, { name, slug })),
    listProjects: (workspaceId: string) =>
      data(client.get<DataResponse<Project[]>>(`${v1}/workspaces/${workspaceId}/projects`)),
    createProject: (workspaceId: string, name: string, description = "") =>
      data(client.post<DataResponse<Project>>(`${v1}/workspaces/${workspaceId}/projects`, { name, description })),
    getProject: (projectId: string) => data(client.get<DataResponse<Project>>(`${v1}/projects/${projectId}`)),
    listProjectMembers: (projectId: string) =>
      data(client.get<DataResponse<ProjectMember[]>>(`${v1}/projects/${projectId}/members`)),
    inviteProjectMember: (projectId: string, email: string, role = "contributor") =>
      data(client.post<DataResponse<ProjectMember>>(`${v1}/projects/${projectId}/members/invite`, { email, role })),
    acceptProjectInvitation: (projectId: string) =>
      data(client.post<DataResponse<ProjectMember>>(`${v1}/projects/${projectId}/members/accept`)),
    addWorkspaceMember: (workspaceId: string, userId: string, role = "member") =>
      client.post<unknown>(`${v1}/workspaces/${workspaceId}/members`, { user_id: userId, role }),
    getProjectWorkflow: (projectId: string) =>
      data(client.get<DataResponse<ProjectWorkflow>>(`${v1}/projects/${projectId}/workflow`)),
    setSimpleProjectWorkflow: (projectId: string) => {
      const statuses = [...SIMPLE_WORKFLOW_STATUSES];
      const transitions = Object.fromEntries(statuses.map((s) => [s, statuses.filter((x) => x !== s)]));
      return data(
        client.put<DataResponse<ProjectWorkflow>>(`${v1}/projects/${projectId}/workflow`, {
          name: "Simple",
          statuses,
          transitions,
        }),
      );
    },

    // Boards
    listBoards: (projectId: string) => data(client.get<DataResponse<Board[]>>(`${v1}/projects/${projectId}/boards`)),
    createBoard: (projectId: string, name: string) =>
      data(client.post<DataResponse<Board>>(`${v1}/projects/${projectId}/boards`, { name })),
    listColumns: (boardId: string) =>
      data(client.get<DataResponse<BoardColumn[]>>(`${v1}/boards/${boardId}/columns`)),
    createColumn: (boardId: string, name: string, mappedTaskStatus: string | null) =>
      data(
        client.post<DataResponse<BoardColumn>>(`${v1}/boards/${boardId}/columns`, {
          name,
          mapped_task_status: mappedTaskStatus,
        }),
      ),
    listCards: (boardId: string) => data(client.get<DataResponse<BoardCard[]>>(`${v1}/boards/${boardId}/cards`)),
    addCard: (boardId: string, taskId: string, columnId: string | null) =>
      data(client.post<DataResponse<BoardCard>>(`${v1}/boards/${boardId}/cards`, { task_id: taskId, column_id: columnId })),
    moveCard: (cardId: string, columnId: string | null) =>
      data(client.post<DataResponse<BoardCard>>(`${v1}/cards/${cardId}/move`, { column_id: columnId })),

    // Tasks
    listTasks: (projectId: string) => data(client.get<DataResponse<Task[]>>(`${v1}/projects/${projectId}/tasks`)),
    searchTasks: (projectId: string, query: { assignee_user_id?: string; status?: string; search_text?: string }) =>
      data(client.post<DataResponse<Task[]>>(`${v1}/projects/${projectId}/tasks/search`, query)),
    createTask: (projectId: string, input: { title: string; description?: string; priority?: string }) =>
      data(client.post<DataResponse<Task>>(`${v1}/projects/${projectId}/tasks`, input)),
    getTask: (taskId: string) => data(client.get<DataResponse<Task>>(`${v1}/tasks/${taskId}`)),
    updateTask: (taskId: string, patch: { title?: string; description?: string }) =>
      data(client.patch<DataResponse<Task>>(`${v1}/tasks/${taskId}`, patch)),
    changeTaskStatus: (taskId: string, status: string) =>
      data(client.post<DataResponse<Task>>(`${v1}/tasks/${taskId}/status`, { status })),
    changeTaskPriority: (taskId: string, priority: string) =>
      data(client.post<DataResponse<Task>>(`${v1}/tasks/${taskId}/priority`, { priority })),
    setTaskDueDate: (taskId: string, dueDate: string | null) =>
      data(client.put<DataResponse<Task>>(`${v1}/tasks/${taskId}/dates`, { due_date: dueDate })),
    listAssignments: (taskId: string) =>
      data(client.get<DataResponse<TaskAssignment[]>>(`${v1}/tasks/${taskId}/assignments`)),
    assignTask: (taskId: string, userId: string) =>
      data(
        client.post<DataResponse<TaskAssignment>>(`${v1}/tasks/${taskId}/assignments`, {
          assignee_user_id: userId,
          is_primary: false,
        }),
      ),
    unassignTask: (taskId: string, userId: string) =>
      client.delete<void>(`${v1}/tasks/${taskId}/assignments/${userId}`),

    // Sprints and swimlanes
    listSprints: (boardId: string) => data(client.get<DataResponse<Sprint[]>>(`${v1}/boards/${boardId}/sprints`)),
    createSprint: (boardId: string, input: { name: string; goal?: string; start_date?: string | null; end_date?: string | null }) =>
      data(client.post<DataResponse<Sprint>>(`${v1}/boards/${boardId}/sprints`, input)),
    startSprint: (sprintId: string) => data(client.post<DataResponse<Sprint>>(`${v1}/sprints/${sprintId}/start`)),
    completeSprint: (sprintId: string) => data(client.post<DataResponse<Sprint>>(`${v1}/sprints/${sprintId}/complete`)),
    cancelSprint: (sprintId: string) => data(client.post<DataResponse<Sprint>>(`${v1}/sprints/${sprintId}/cancel`)),
    sprintVelocity: (sprintId: string) =>
      data(client.get<DataResponse<{ sprint_id: string; velocity: number }>>(`${v1}/sprints/${sprintId}/velocity`)),
    sprintBurndown: (sprintId: string) => data(client.get<DataResponse<Burndown>>(`${v1}/sprints/${sprintId}/burndown`)),
    assignToSprint: (cardId: string, sprintId: string) =>
      client.post<unknown>(`${v1}/cards/${cardId}/assign-to-sprint`, { sprint_id: sprintId }),
    removeFromSprint: (cardId: string) => client.post<unknown>(`${v1}/cards/${cardId}/remove-from-sprint`),
    setEstimate: (cardId: string, value: number) =>
      client.put<unknown>(`${v1}/cards/${cardId}/estimate`, { estimate_type: "story_points", value }),
    setSwimlaneStrategy: (boardId: string, strategy: string) =>
      client.post<unknown>(`${v1}/boards/${boardId}/swimlane-strategy`, { strategy }),
    swimlaneGroups: (boardId: string) =>
      data(client.get<DataResponse<SwimlaneGroup[]>>(`${v1}/boards/${boardId}/swimlanes/dynamic-groups`)),

    // Automation gates: checklists and approvals
    listChecklistItems: (transitionId: string) =>
      data(client.get<DataResponse<ChecklistItem[]>>(`${v1}/transitions/${transitionId}/checklist-items`)),
    addChecklistItem: (transitionId: string, label: string) =>
      data(client.post<DataResponse<ChecklistItem>>(`${v1}/transitions/${transitionId}/checklist-items`, { label })),
    deleteChecklistItem: (itemId: string) => client.delete<void>(`${v1}/checklist-items/${itemId}`),
    completeChecklistItem: (itemId: string, taskId: string) =>
      client.post<unknown>(`${v1}/checklist-items/${itemId}/complete`, { task_id: taskId }),
    listRules: (transitionId: string) =>
      data(client.get<DataResponse<TransitionRule[]>>(`${v1}/transitions/${transitionId}/rules`)),
    addRule: (transitionId: string, ruleType: string, config: Record<string, unknown> = {}) =>
      data(client.post<DataResponse<TransitionRule>>(`${v1}/transitions/${transitionId}/rules`, { rule_type: ruleType, config })),
    deleteRule: (ruleId: string) => client.delete<void>(`${v1}/rules/${ruleId}`),
    transitionGate: (transitionId: string, taskId: string) =>
      data(client.get<DataResponse<TransitionGate>>(`${v1}/transitions/${transitionId}/tasks/${taskId}/gate`)),
    requestApproval: (transitionId: string, taskId: string) =>
      client.post<unknown>(`${v1}/transitions/${transitionId}/approvals`, { task_id: taskId }),
    decideApproval: (approvalId: string, approved: boolean, reason = "") =>
      client.post<unknown>(`${v1}/approvals/${approvalId}/decide`, { approved, reason }),

    // Labels, subtasks, dependencies, archive
    listLabels: (projectId: string) => data(client.get<DataResponse<Label[]>>(`${v1}/projects/${projectId}/labels`)),
    createLabel: (projectId: string, name: string, color: string) =>
      data(client.post<DataResponse<Label>>(`${v1}/projects/${projectId}/labels`, { name, color })),
    taskLabels: (taskId: string) => data(client.get<DataResponse<Label[]>>(`${v1}/tasks/${taskId}/labels`)),
    attachLabel: (taskId: string, labelId: string) => client.post<unknown>(`${v1}/tasks/${taskId}/labels/${labelId}`),
    detachLabel: (taskId: string, labelId: string) => client.delete<void>(`${v1}/tasks/${taskId}/labels/${labelId}`),
    subtasks: (taskId: string) => data(client.get<DataResponse<Task[]>>(`${v1}/tasks/${taskId}/subtasks`)),
    setParent: (taskId: string, parentTaskId: string | null) =>
      data(client.put<DataResponse<Task>>(`${v1}/tasks/${taskId}/parent`, { parent_task_id: parentTaskId })),
    blockedBy: (taskId: string) => data(client.get<DataResponse<Task[]>>(`${v1}/tasks/${taskId}/blocked-by`)),
    addDependency: (taskId: string, dependsOnTaskId: string) =>
      client.post<unknown>(`${v1}/tasks/${taskId}/dependencies`, { depends_on_task_id: dependsOnTaskId }),
    removeDependency: (taskId: string, dependsOnTaskId: string) =>
      client.delete<void>(`${v1}/tasks/${taskId}/dependencies/${dependsOnTaskId}`),
    archiveTask: (taskId: string) => client.post<unknown>(`${v1}/tasks/${taskId}/archive`),
    restoreTask: (taskId: string) => client.post<unknown>(`${v1}/tasks/${taskId}/restore`),
    renameColumn: (columnId: string, name: string) => client.patch<unknown>(`${v1}/columns/${columnId}`, { name }),
    setWipLimit: (columnId: string, wipLimit: number | null) =>
      client.put<unknown>(`${v1}/columns/${columnId}/wip-limit`, { wip_limit: wipLimit }),
    deleteColumn: (columnId: string) => client.delete<void>(`${v1}/columns/${columnId}`),
    archiveProject: (projectId: string) => client.post<unknown>(`${v1}/projects/${projectId}/archive`),

    // Shifts and leave
    listShifts: (orgId: string) => data(client.get<DataResponse<StaffShift[]>>(`${v1}/organizations/${orgId}/shifts`)),
    addShift: (
      orgId: string,
      input: { user_id: string; weekday: number; start_time: string; end_time: string; timezone?: string },
    ) =>
      data(client.post<DataResponse<StaffShift>>(`${v1}/organizations/${orgId}/shifts`, input)),
    deleteShift: (orgId: string, shiftId: string) => client.delete<void>(`${v1}/organizations/${orgId}/shifts/${shiftId}`),
    /** Managers: is the Discord bot alive and are replies reaching Discord? (403 for others) */
    opsStatus: (orgId: string) =>
      data(client.get<DataResponse<OpsStatus>>(`${v1}/organizations/${orgId}/ops/status`)),
    getAutoAssign: (orgId: string) =>
      data(client.get<DataResponse<{ enabled: boolean }>>(`${v1}/organizations/${orgId}/staff/auto-assign`)),
    setAutoAssign: (orgId: string, enabled: boolean) =>
      data(client.put<DataResponse<{ enabled: boolean }>>(`${v1}/organizations/${orgId}/staff/auto-assign`, { enabled })),
    runAutoAssign: (orgId: string) =>
      data(client.post<DataResponse<TicketMove[]>>(`${v1}/organizations/${orgId}/staff/auto-assign/run`, {})),
    onNow: (orgId: string, tz: string) =>
      data(client.get<DataResponse<StaffShift[]>>(`${v1}/organizations/${orgId}/staff/on-now?tz=${encodeURIComponent(tz)}`)),
    listLeave: (orgId: string) => data(client.get<DataResponse<LeaveRequest[]>>(`${v1}/organizations/${orgId}/leave-requests`)),
    requestLeave: (orgId: string, input: { start_date: string; end_date: string; reason: string }, tz: string) =>
      data(
        client.post<DataResponse<LeaveRequest>>(
          `${v1}/organizations/${orgId}/leave-requests?tz=${encodeURIComponent(tz)}`,
          input,
        ),
      ),
    decideLeave: (orgId: string, leaveId: string, approved: boolean) =>
      data(client.post<DataResponse<LeaveRequest>>(`${v1}/organizations/${orgId}/leave-requests/${leaveId}/decide`, { approved })),
    cancelLeave: (orgId: string, leaveId: string, tz: string) =>
      data(
        client.post<DataResponse<LeaveRequest>>(
          `${v1}/organizations/${orgId}/leave-requests/${leaveId}/cancel?tz=${encodeURIComponent(tz)}`,
        ),
      ),

    // Commissions (recorded and calculated only)
    listCommissionRules: (orgId: string) =>
      data(client.get<DataResponse<CommissionRule[]>>(`${v1}/organizations/${orgId}/commissions/rules`)),
    setCommissionRule: (orgId: string, userId: string, rule: { kind: string; value: string; currency?: string | null }) =>
      data(client.put<DataResponse<CommissionRule>>(`${v1}/organizations/${orgId}/commissions/rules/${userId}`, rule)),
    deleteCommissionRule: (orgId: string, userId: string) =>
      client.delete<void>(`${v1}/organizations/${orgId}/commissions/rules/${userId}`),
    commissionStatements: (orgId: string, month: string) =>
      data(
        client.get<DataResponse<CommissionStatement[]>>(
          `${v1}/organizations/${orgId}/commissions/statements?month=${encodeURIComponent(month)}`,
        ),
      ),
    monthlyReport: (orgId: string, month: string) =>
      data(
        client.get<DataResponse<MonthlyReport>>(
          `${v1}/organizations/${orgId}/reports/monthly?month=${encodeURIComponent(month)}`,
        ),
      ),
    commissionStatementsCsv: (orgId: string, month: string) =>
      client.getBlob(`${v1}/organizations/${orgId}/commissions/statements.csv?month=${encodeURIComponent(month)}`),
    approveCommissionStatement: (orgId: string, userId: string, month: string) =>
      data(
        client.post<DataResponse<CommissionStatement>>(`${v1}/organizations/${orgId}/commissions/approvals`, {
          user_id: userId,
          month,
        }),
      ),

    // Customers
    listCustomers: (orgId: string, params: { page?: number; page_size?: number; q?: string } = {}) => {
      const query = new URLSearchParams({ page: String(params.page ?? 1), page_size: String(params.page_size ?? 50) });
      if (params.q?.trim()) query.set("q", params.q.trim());
      return client.get<PagedResponse<Customer>>(`${v1}/organizations/${orgId}/customers?${query}`);
    },
    getCustomer: (orgId: string, discordUserId: string) =>
      data(client.get<DataResponse<Customer>>(`${v1}/organizations/${orgId}/customers/${encodeURIComponent(discordUserId)}`)),

    // Orders
    listOrders: (
      orgId: string,
      params: {
        page?: number;
        page_size?: number;
        ticket_id?: string;
        payment_status?: string;
        fulfillment_status?: string;
        customer_discord_user_id?: string;
      } = {},
    ) => {
      const query = new URLSearchParams({ page: String(params.page ?? 1), page_size: String(params.page_size ?? 20) });
      if (params.ticket_id) query.set("ticket_id", params.ticket_id);
      if (params.payment_status) query.set("payment_status", params.payment_status);
      if (params.fulfillment_status) query.set("fulfillment_status", params.fulfillment_status);
      if (params.customer_discord_user_id) query.set("customer_discord_user_id", params.customer_discord_user_id);
      return client.get<PagedResponse<Order>>(`${v1}/organizations/${orgId}/orders?${query}`);
    },
    createOrder: (orgId: string, input: OrderInput) =>
      data(client.post<DataResponse<Order>>(`${v1}/organizations/${orgId}/orders`, input)),
    getOrder: (orgId: string, orderId: string) =>
      data(client.get<DataResponse<Order>>(`${v1}/organizations/${orgId}/orders/${orderId}`)),
    updateOrder: (orgId: string, orderId: string, patch: OrderPatch) =>
      data(client.patch<DataResponse<Order>>(`${v1}/organizations/${orgId}/orders/${orderId}`, patch)),
    listOrderPayments: (orgId: string, orderId: string) =>
      data(client.get<DataResponse<OrderPayment[]>>(`${v1}/organizations/${orgId}/orders/${orderId}/payments`)),
    recordOrderPayment: (orgId: string, orderId: string, input: OrderPaymentInput) =>
      data(
        client.post<DataResponse<{ order: Order; payment: OrderPayment }>>(
          `${v1}/organizations/${orgId}/orders/${orderId}/payments`,
          input,
        ),
      ),
    voidOrderPayment: (orgId: string, orderId: string, paymentId: string) =>
      data(
        client.post<DataResponse<{ order: Order; payment: OrderPayment }>>(
          `${v1}/organizations/${orgId}/orders/${orderId}/payments/${paymentId}/void`,
          {},
        ),
      ),

    // Comments
    listComments: (taskId: string) => data(client.get<DataResponse<TaskComment[]>>(`${v1}/tasks/${taskId}/comments`)),
    addComment: (taskId: string, body: string, mentionedUserIds: string[] = []) =>
      data(
        client.post<DataResponse<TaskComment>>(`${v1}/tasks/${taskId}/comments`, {
          body,
          mentioned_user_ids: mentionedUserIds,
        }),
      ),
    editComment: (commentId: string, body: string) =>
      data(client.patch<DataResponse<TaskComment>>(`${v1}/task-comments/${commentId}`, { body })),
    deleteComment: (commentId: string) => client.delete<void>(`${v1}/task-comments/${commentId}`),

    // Links between tasks and orders/tickets
    listTaskLinks: (taskId: string) => data(client.get<DataResponse<TaskLink[]>>(`${v1}/tasks/${taskId}/links`)),
    addTaskLink: (taskId: string, kind: TaskLinkKind, targetId: string) =>
      data(client.post<DataResponse<TaskLink>>(`${v1}/tasks/${taskId}/links`, { kind, target_id: targetId })),
    removeTaskLink: (linkId: string) => client.delete<void>(`${v1}/task-links/${linkId}`),
    listLinkedTasks: (kind: TaskLinkKind, targetId: string) =>
      data(
        client.get<DataResponse<LinkedTask[]>>(
          `${v1}/linked-tasks?kind=${kind}&target_id=${encodeURIComponent(targetId)}`,
        ),
      ),

    // Automations (workflow engine)
    listAutomations: (projectId: string) =>
      data(client.get<DataResponse<Automation[]>>(`${v1}/projects/${projectId}/workflows`)),
    createAutomation: (projectId: string, name: string) =>
      data(client.post<DataResponse<Automation>>(`${v1}/projects/${projectId}/workflows`, { name })),
    listStates: (workflowId: string) =>
      data(client.get<DataResponse<AutomationState[]>>(`${v1}/workflows/${workflowId}/states`)),
    createState: (workflowId: string, name: string, flags: { is_initial?: boolean; is_final?: boolean } = {}) =>
      data(client.post<DataResponse<AutomationState>>(`${v1}/workflows/${workflowId}/states`, { name, ...flags })),
    listTransitions: (workflowId: string) =>
      data(client.get<DataResponse<AutomationTransition[]>>(`${v1}/workflows/${workflowId}/transitions`)),
    createTransition: (workflowId: string, name: string, fromStateId: string, toStateId: string) =>
      data(
        client.post<DataResponse<AutomationTransition>>(`${v1}/workflows/${workflowId}/transitions`, {
          name,
          from_state_id: fromStateId,
          to_state_id: toStateId,
        }),
      ),
    listActions: (transitionId: string) =>
      data(client.get<DataResponse<AutomationAction[]>>(`${v1}/transitions/${transitionId}/actions`)),
    addAction: (transitionId: string, actionType: string, config: Record<string, unknown>) =>
      data(
        client.post<DataResponse<AutomationAction>>(`${v1}/transitions/${transitionId}/actions`, {
          action_type: actionType,
          config,
        }),
      ),
    enrollTask: (workflowId: string, taskId: string) =>
      data(client.post<DataResponse<AutomationTaskState>>(`${v1}/workflows/${workflowId}/enroll`, { task_id: taskId })),
    getTaskState: (workflowId: string, taskId: string) =>
      data(client.get<DataResponse<AutomationTaskState>>(`${v1}/workflows/${workflowId}/tasks/${taskId}/state`)),
    runTransition: (workflowId: string, taskId: string, transitionId: string, reason = "") =>
      data(
        client.post<DataResponse<AutomationTaskState>>(`${v1}/workflows/${workflowId}/tasks/${taskId}/transition`, {
          transition_id: transitionId,
          reason,
        }),
      ),
    listRuns: (workflowId: string, taskId: string) =>
      data(client.get<DataResponse<AutomationRun[]>>(`${v1}/workflows/${workflowId}/tasks/${taskId}/history`)),

    // Notifications and audit log
    listNotifications: (page = 1) =>
      client.get<PagedResponse<Notification>>(`${v1}/users/me/notifications?page=${page}&page_size=50`),
    unreadNotificationCount: () =>
      data(client.get<DataResponse<{ count: number }>>(`${v1}/users/me/notifications/unread-count`)),
    markNotificationRead: (id: string) => client.post<unknown>(`${v1}/users/me/notifications/${id}/read`),
    markAllNotificationsRead: () => client.post<unknown>(`${v1}/users/me/notifications/read-all`),
    listAuditLog: (orgId: string, params: { source?: string; limit?: number } = {}) => {
      const query = new URLSearchParams();
      if (params.source) query.set("source", params.source);
      query.set("limit", String(params.limit ?? 100));
      return data(client.get<DataResponse<AuditLogEntry[]>>(`${v1}/organizations/${orgId}/audit-logs?${query}`));
    },
  };
}
