import { Suspense, lazy } from "react";
import { LoadingState } from "./components/AsyncState";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import { AuthProvider } from "./auth/AuthContext";
import { I18nProvider, LanguageRoot } from "./i18n/I18n";
import { SignedOutLanguageToggle } from "./i18n/LanguageToggle";
import { ProtectedRoute } from "./auth/ProtectedRoute";
import { LoginPage } from "./auth/LoginPage";
import { FindOrganizationPage } from "./auth/FindOrganizationPage";
import { ResetPasswordPage } from "./auth/ResetPasswordPage";
import { VerifyEmailPage } from "./auth/VerifyEmailPage";
import { SignUpPage } from "./auth/SignUpPage";
import { AcceptInvitationPage } from "./auth/AcceptInvitationPage";
import { AppShell } from "./layout/AppShell";
import { DashboardHomePage } from "./pages/DashboardHomePage";
import { TicketsPage } from "./pages/TicketsPage";
import { MembersPage } from "./pages/MembersPage";
import { MemberDetailPage } from "./pages/MemberDetailPage";
import { RolesPage } from "./pages/RolesPage";
import { SettingsPage } from "./pages/SettingsPage";
import { InvitationsPage } from "./pages/InvitationsPage";
import { TicketDetailPage } from "./pages/TicketDetailPage";
import { DiscordPage } from "./pages/DiscordPage";
import { NotFoundPage } from "./pages/NotFoundPage";
import { WorkPage } from "./work/WorkPage";
import { OrdersPage } from "./orders/OrdersPage";
import { CustomerPage } from "./customers/CustomerPage";
import { PrivacyPage } from "./auth/PrivacyPage";
import { CustomersPage } from "./customers/CustomersPage";
import { OrderPage } from "./orders/OrderPage";
import { CommissionsPage } from "./orders/CommissionsPage";
// Loaded when first opened: managers only, and it keeps the main bundle small.
const ReportsPage = lazy(() => import("./reports/ReportsPage").then((m) => ({ default: m.ReportsPage })));
import { ProjectPage } from "./work/ProjectPage";
import { TaskPage } from "./work/TaskPage";
import { AutomationsPage } from "./work/AutomationsPage";
import { SprintsPage } from "./work/SprintsPage";
import { SchedulePage } from "./work/SchedulePage";
import { NotificationsPage } from "./work/NotificationsPage";
import { AuditLogPage } from "./work/AuditLogPage";

export function App() {
  return (
    <BrowserRouter>
      <I18nProvider>
        <AuthProvider>
          <SignedOutLanguageToggle />
          <LanguageRoot>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route path="/verify-email" element={<VerifyEmailPage />} />
              <Route path="/reset-password" element={<ResetPasswordPage />} />
              <Route
                path="/find-organization"
                element={<FindOrganizationPage />}
              />
              <Route path="/signup" element={<SignUpPage />} />
              <Route path="/privacy" element={<PrivacyPage />} />
              <Route
                path="/accept-invitation"
                element={<AcceptInvitationPage />}
              />
              <Route element={<ProtectedRoute />}>
                <Route element={<AppShell />}>
                  <Route index element={<DashboardHomePage />} />
                  <Route path="tickets" element={<TicketsPage />} />
                  <Route
                    path="tickets/:ticketId"
                    element={<TicketDetailPage />}
                  />
                  <Route path="orders" element={<OrdersPage />} />
                  <Route path="customers" element={<CustomersPage />} />
                  <Route path="customers/:discordUserId" element={<CustomerPage />} />
                  <Route path="orders/:orderId" element={<OrderPage />} />
                  <Route path="commissions" element={<CommissionsPage />} />
                  <Route
                    path="reports"
                    element={
                      <Suspense fallback={<LoadingState label="Loading the report…" />}>
                        <ReportsPage />
                      </Suspense>
                    }
                  />
                  <Route path="work" element={<WorkPage />} />
                  <Route path="schedule" element={<SchedulePage />} />
                  <Route path="projects/:projectId" element={<ProjectPage />} />
                  <Route
                    path="projects/:projectId/automations"
                    element={<AutomationsPage />}
                  />
                  <Route
                    path="projects/:projectId/sprints"
                    element={<SprintsPage />}
                  />
                  <Route path="tasks/:taskId" element={<TaskPage />} />
                  <Route path="notifications" element={<NotificationsPage />} />
                  <Route path="audit-log" element={<AuditLogPage />} />
                  <Route path="members" element={<MembersPage />} />
                  <Route
                    path="members/:userId"
                    element={<MemberDetailPage />}
                  />
                  <Route path="roles" element={<RolesPage />} />
                  <Route path="invitations" element={<InvitationsPage />} />
                  <Route path="discord" element={<DiscordPage />} />
                  <Route path="settings" element={<SettingsPage />} />
                  <Route path="*" element={<NotFoundPage />} />
                </Route>
              </Route>
            </Routes>
          </LanguageRoot>
        </AuthProvider>
      </I18nProvider>
    </BrowserRouter>
  );
}
