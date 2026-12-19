import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  ApiRequestError,
  type TicketAttachment,
  type TicketDetail,
  type TicketMessage,
  type UserProfile,
} from "@guilddesk/api-client";
import { useAuth } from "../auth/AuthContext";
import { api } from "../api/apiClient";
import { EmptyState, ErrorState, LoadingState } from "../components/AsyncState";
import { StatusBadge } from "../components/StatusBadge";
import styles from "./TicketDetailPage.module.css";
import { TicketOrders } from "../orders/TicketOrders";
import { LinkedTasks } from "../work/TaskLinks";
import { useOrgMembers } from "../work/workUtils";
import { T, dateLocale } from "../i18n/I18n";
import { DeliveryStatus, TicketReplyBox } from "./TicketReply";
import { EscalationPanel, PriorityControl } from "./TicketTriage";
import { TicketTimeline } from "./TicketTimeline";

/** While a website reply is on its way to Discord, the conversation is refreshed this often. */
const DELIVERY_POLL_MS = 3000;

/** Image types previewed inline. SVG is excluded: it can carry script. */
const PREVIEWABLE = new Set(["image/png", "image/jpeg", "image/gif", "image/webp"]);

type Names = Record<string, string>;

/** A person's label: their Discord name when the bot has reported it, else their Discord ID. */
/** Who did something: the GuildDesk member when known (directly, or through a linked Discord
 * account), else the Discord name the bot reported, else the ID. */
interface People {
  names: Names;
  /** Discord user ID -> GuildDesk user ID, for members who linked their Discord account. */
  linked: Names;
  members: UserProfile[];
}

const NOBODY: People = { names: {}, linked: {}, members: [] };

function who(discordUserId: string | null, userId: string | null, people: People = NOBODY): string {
  const member = (id: string | null | undefined) => (id ? people.members.find((m) => m.id === id) : undefined);
  const known = member(userId) ?? member(discordUserId ? people.linked[discordUserId] : null);
  if (known) return known.display_name || known.email;
  if (discordUserId) return people.names[discordUserId] ?? `Discord user ${discordUserId}`;
  if (userId) return "GuildDesk staff";
  return "Unknown";
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function AttachmentRow({ orgId, attachment, names }: { orgId: string; attachment: TicketAttachment; names: People }) {
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!PREVIEWABLE.has(attachment.content_type)) return;
    let url: string | null = null;
    let cancelled = false;
    api.ticketDetail
      .downloadAttachment(orgId, attachment.ticket_id, attachment.id)
      .then((blob) => {
        if (cancelled) return;
        url = URL.createObjectURL(blob);
        setPreviewUrl(url);
      })
      .catch(() => undefined); // the download button still works
    return () => {
      cancelled = true;
      if (url) URL.revokeObjectURL(url);
    };
  }, [orgId, attachment]);

  async function handleDownload(): Promise<void> {
    setError(null);
    try {
      const blob = await api.ticketDetail.downloadAttachment(orgId, attachment.ticket_id, attachment.id);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = attachment.filename;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      setError(err instanceof ApiRequestError ? err.message : "Couldn't download this file.");
    }
  }

  return (
    <li className={styles.attachment}>
      {previewUrl && <img src={previewUrl} alt={attachment.filename} className={styles.preview} />}
      <div>
        <div>{attachment.filename}</div>
        <div className={styles.muted}>
          {formatSize(attachment.size_bytes)} · {who(attachment.uploaded_by_discord_user_id, attachment.uploaded_by_user_id, names)} ·{" "}
          {new Date(attachment.created_at).toLocaleString(dateLocale())}
        </div>
        {error && <p role="alert">{error}</p>}
      </div>
      <button type="button" onClick={() => void handleDownload()}>
        <T>Download</T>
      </button>
    </li>
  );
}

/**
 * /tickets/:ticketId — a ticket's details, its whole conversation (as archived from Discord,
 * oldest first) and its attachments. Staff can mark it resolved or reopen it here; claiming,
 * transferring and closing happen in Discord, where the bot keeps the channel and the archive in step.
 */
export function TicketDetailPage() {
  const { user } = useAuth();
  const orgId = user?.org_id;
  const { ticketId } = useParams<{ ticketId: string }>();
  const [ticket, setTicket] = useState<TicketDetail | null>(null);
  const [messages, setMessages] = useState<TicketMessage[]>([]);
  const [attachments, setAttachments] = useState<TicketAttachment[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [reloadToken, setReloadToken] = useState(0);
  const [discordNames, setNames] = useState<Names>({});
  const [linked, setLinked] = useState<Names>({});
  const members = useOrgMembers(orgId);
  const names: People = { names: discordNames, linked, members };

  // Members who linked their Discord account: their tickets show their GuildDesk name.
  useEffect(() => {
    if (!orgId) return;
    let cancelled = false;
    api.discord
      .listMemberLinks(orgId)
      .then((links) => {
        if (!cancelled) setLinked(Object.fromEntries(links.map((l) => [l.discord_user_id, l.user_id])));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [orgId]);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  function putMessage(message: TicketMessage) {
    setMessages((current) =>
      current.some((m) => m.id === message.id)
        ? current.map((m) => (m.id === message.id ? message : m))
        : [...current, message],
    );
  }

  // Replies waiting for the bot: check back until each is sent or failed.
  const waiting = messages.some((m) => m.delivery_status === "pending");
  useEffect(() => {
    if (!waiting || !orgId || !ticketId) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      api.ticketDetail
        .listAllMessages(orgId, ticketId)
        .then((fresh) => {
          if (!cancelled) setMessages(fresh);
        })
        .catch(() => undefined);
    }, DELIVERY_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [waiting, orgId, ticketId]);

  async function runAction(action: "resolve" | "reopen") {
    if (!orgId || !ticketId) return;
    setBusy(true);
    setActionError(null);
    try {
      const wasClosed = ticket?.status === "closed";
      const updated = await api.ticketDetail[action](orgId, ticketId);
      setTicket(updated);
      // A reopened closed ticket gets a notice for its Discord channel: show it and its status.
      if (wasClosed) setMessages(await api.ticketDetail.listAllMessages(orgId, ticketId));
    } catch (err: unknown) {
      setActionError(err instanceof ApiRequestError ? err.message : "Could not update this ticket.");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!orgId || !ticketId) return;
    let cancelled = false;
    setIsLoading(true);
    setError(null);
    setNotFound(false);
    Promise.all([
      api.ticketDetail.get(orgId, ticketId),
      api.ticketDetail.listAllMessages(orgId, ticketId),
      api.ticketDetail.listAttachments(orgId, ticketId),
    ])
      .then(([ticketResult, messageResult, attachmentResult]) => {
        if (cancelled) return;
        setTicket(ticketResult);
        setMessages(messageResult);
        setAttachments(attachmentResult);
        const ids = [
          ticketResult.opener_discord_user_id,
          ticketResult.claimed_by_discord_user_id,
          ticketResult.closed_by_discord_user_id,
          ticketResult.resolved_by_discord_user_id ?? null,
          ...messageResult.map((m) => m.author_discord_user_id),
          ...attachmentResult.map((a) => a.uploaded_by_discord_user_id),
        ].filter((id): id is string => Boolean(id));
        // Names are a nicety: if they can't be loaded, the page still shows the IDs.
        api.ticketDetail
          .discordNames(orgId, ids)
          .then((found) => {
            if (!cancelled) setNames(found);
          })
          .catch(() => undefined);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        if (err instanceof ApiRequestError && err.status === 404) {
          setNotFound(true);
        } else {
          setError(err instanceof ApiRequestError ? err.message : "Failed to load this ticket.");
        }
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [orgId, ticketId, reloadToken]);

  return (
    <div>
      <Link to="/tickets" className={styles.backLink}>
        <T>← Back to tickets</T>
      </Link>
      {isLoading ? (
        <LoadingState label="Loading ticket…" />
      ) : notFound ? (
        <>
          <h1><T>Ticket not found</T></h1>
          <p><T>This ticket doesn't exist in your organization.</T></p>
        </>
      ) : error ? (
        <ErrorState message={error} onRetry={() => setReloadToken((n) => n + 1)} />
      ) : (
        ticket && orgId && (
          <>
            <h1>
              #{ticket.ticket_number} {ticket.title}
            </h1>
            <dl className={styles.meta}>
              <dt><T>Status</T></dt>
              <dd>
                <StatusBadge status={ticket.status} />
                {(ticket.status === "open" || ticket.status === "claimed") && (
                  <button type="button" className="primary" aria-busy={busy} disabled={busy}
                    style={{ marginInlineStart: "0.75rem" }} onClick={() => void runAction("resolve")}>
                    <T>Mark resolved</T>
                  </button>
                )}
                {(ticket.status === "resolved" || ticket.status === "closed") && (
                  <button type="button" aria-busy={busy} disabled={busy}
                    style={{ marginInlineStart: "0.75rem" }} onClick={() => void runAction("reopen")}>
                    <T>Reopen</T>
                  </button>
                )}
                {actionError && <p role="alert"><T>{actionError}</T></p>}
              </dd>
              <dt><T>Priority</T></dt>
              <dd>
                <PriorityControl orgId={orgId} ticket={ticket} onChange={setTicket} />
              </dd>
              <dt><T>Opened by</T></dt>
              <dd>
                {ticket.opener_discord_user_id ? (
                  <Link to={`/customers/${ticket.opener_discord_user_id}`}>
                    {who(ticket.opener_discord_user_id, ticket.opener_user_id, names)}
                  </Link>
                ) : (
                  who(ticket.opener_discord_user_id, ticket.opener_user_id, names)
                )}
              </dd>
              <dt><T>Claimed by</T></dt>
              <dd>
                {ticket.claimed_by_discord_user_id || ticket.claimed_by_user_id
                  ? who(ticket.claimed_by_discord_user_id, ticket.claimed_by_user_id, names)
                  : "Nobody yet"}
              </dd>
              <dt><T>Opened</T></dt>
              <dd>{new Date(ticket.created_at).toLocaleString(dateLocale())}</dd>
              {ticket.resolved_at && (
                <>
                  <dt><T>Resolved</T></dt>
                  <dd>
                    {new Date(ticket.resolved_at).toLocaleString(dateLocale())} by{" "}
                    {who(ticket.resolved_by_discord_user_id ?? null, ticket.resolved_by_user_id ?? null, names)}
                  </dd>
                </>
              )}
              {ticket.closed_at && (
                <>
                  <dt><T>Closed</T></dt>
                  <dd>
                    {new Date(ticket.closed_at).toLocaleString(dateLocale())} by{" "}
                    {who(ticket.closed_by_discord_user_id, ticket.closed_by_user_id, names)}
                  </dd>
                </>
              )}
              <dt><T>Discord channel</T></dt>
              <dd>{ticket.discord_channel_id}</dd>
            </dl>

            <EscalationPanel orgId={orgId} ticket={ticket} members={members} currentUserId={user?.id}
              onChange={setTicket} />

            <h2><T>Conversation</T></h2>
            {messages.length === 0 ? (
              <EmptyState message="No messages yet." />
            ) : (
              <ol className={styles.conversation} aria-label="Conversation">
                {messages.map((message) => (
                  <li key={message.id} className={message.is_internal ? `${styles.message} ${styles.internal}` : styles.message}>
                    <div className={styles.messageHeader}>
                      <span>{who(message.author_discord_user_id, message.author_user_id, names)}</span>
                      <time dateTime={message.created_at}>{new Date(message.created_at).toLocaleString(dateLocale())}</time>
                      {message.is_internal && <span><T>Internal note</T></span>}
                      <DeliveryStatus orgId={orgId} message={message} onChange={putMessage} />
                    </div>
                    <p className={styles.messageBody}>{message.body}</p>
                  </li>
                ))}
              </ol>
            )}
            {ticket.status !== "closed" && (
              <TicketReplyBox orgId={orgId} ticketId={ticket.id} onSent={putMessage} />
            )}

            <h2><T>Attachments</T></h2>
            {attachments.length === 0 ? (
              <EmptyState message="No attachments." />
            ) : (
              <ul className={styles.attachments} aria-label="Attachments">
                {attachments.map((attachment) => (
                  <AttachmentRow key={attachment.id} orgId={orgId} attachment={attachment} names={names} />
                ))}
              </ul>
            )}

            {orgId && (
              <TicketOrders
                orgId={orgId}
                ticketId={ticket.id}
                defaultAssigneeUserId={
                  ticket.claimed_by_user_id ??
                  (ticket.claimed_by_discord_user_id ? linked[ticket.claimed_by_discord_user_id] : null) ??
                  null
                }
              />
            )}
            <TicketTimeline
              orgId={orgId}
              ticketId={ticket.id}
              name={(discordUserId, userId) => who(discordUserId, userId, names)}
              version={`${ticket.status}|${ticket.priority}|${ticket.escalated_at}|${ticket.claimed_by_discord_user_id}`}
            />
            <LinkedTasks kind="ticket" targetId={ticket.id} />
          </>
        )
      )}
    </div>
  );
}
