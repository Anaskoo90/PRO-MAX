import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ApiRequestError, type Role, type UserProfile } from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { ErrorState, LoadingState } from "../components/AsyncState";
import { StatusBadge } from "../components/StatusBadge";
import styles from "./MemberDetailPage.module.css";

export function MemberDetailPage() {
  const { user } = useAuth();
  const { userId } = useParams<{ userId: string }>();
  const [member, setMember] = useState<UserProfile | null>(null);
  const [roles, setRoles] = useState<Role[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [isChangingStatus, setIsChangingStatus] = useState(false);

  async function changeStatus(action: "suspend" | "reactivate"): Promise<void> {
    if (!member) return;
    let reason = "";
    if (action === "suspend") {
      reason = (window.prompt(`Suspend ${member.display_name}? They are signed out and cannot sign in until reactivated.\n\nReason (recorded in the audit log):`) ?? "").trim();
      if (!reason) return;
    } else if (!window.confirm(`Reactivate ${member.display_name}?`)) {
      return;
    }
    setIsChangingStatus(true);
    setStatusError(null);
    try {
      setMember(
        action === "suspend"
          ? await api.organizations.suspendMember(member.id, reason)
          : await api.organizations.reactivateMember(member.id),
      );
    } catch (err) {
      setStatusError(
        err instanceof ApiRequestError && err.status === 403
          ? "You don't have permission to change this member's status."
          : err instanceof ApiRequestError
            ? err.message
            : "Couldn't change this member's status.",
      );
    } finally {
      setIsChangingStatus(false);
    }
  }

  const orgId = user?.org_id;

  useEffect(() => {
    if (!orgId || !userId) return;
    let cancelled = false;
    setIsLoading(true);
    setError(null);

    Promise.all([api.organizations.getMember(orgId, userId), api.roles.listForMember(orgId, userId)])
      .then(([memberResult, rolesResult]) => {
        if (cancelled) return;
        setMember(memberResult);
        setRoles(rolesResult);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(err instanceof ApiRequestError ? err.message : "Failed to load this member.");
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [orgId, userId]);

  return (
    <div>
      <Link to="/members" className={styles.backLink}>
        ← Back to members
      </Link>
      <h1>Member details</h1>

      {error && <ErrorState message={error} />}

      {isLoading ? (
        <LoadingState label="Loading member…" />
      ) : (
        member && (
          <div className={styles.card}>
            <dl className={styles.detailList}>
              <dt>Name</dt>
              <dd>{member.display_name}</dd>
              <dt>Email</dt>
              <dd>{member.email}</dd>
              <dt>Status</dt>
              <dd>
                <StatusBadge status={member.status} />
              </dd>
              <dt>Multi-factor authentication</dt>
              <dd>{member.mfa_enabled ? "Enabled" : "Not enabled"}</dd>
              <dt>Roles</dt>
              <dd>
                {roles && roles.length > 0 ? (
                  <ul className={styles.roleList}>
                    {roles.map((role) => (
                      <li key={role.id}>{role.name}</li>
                    ))}
                  </ul>
                ) : (
                  <span className={styles.noRoles}>No roles assigned</span>
                )}
              </dd>
            </dl>
            <p className={styles.hint}>
              To assign or remove roles for this member, use the <Link to="/roles">Roles</Link> page.
            </p>
            {member.id !== user?.id && member.status === "active" && (
              <button type="button" onClick={() => void changeStatus("suspend")} disabled={isChangingStatus}>
                Suspend member
              </button>
            )}
            {member.status === "suspended" && (
              <button type="button" onClick={() => void changeStatus("reactivate")} disabled={isChangingStatus}>
                Reactivate member
              </button>
            )}
            {statusError && <p role="alert">{statusError}</p>}
          </div>
        )
      )}
    </div>
  );
}
