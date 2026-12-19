import { Link } from "react-router-dom";
import { T } from "../i18n/I18n";
import styles from "./PrivacyPage.module.css";

/** What GuildDesk keeps, for how long, and how to ask for it to be removed. Public. */
export function PrivacyPage() {
  return (
    <main className={styles.page}>
      <h1><T>Privacy</T></h1>
      <p className={styles.muted}><T>Last updated: 19 December 2026</T></p>
      <p>
        <T>Stores use GuildDesk to run customer support on Discord. The store decides what happens to its data; the GuildDesk team runs the service for it. This page says what is kept, for how long, and how to ask for it to be removed.</T>
      </p>

      <h2><T>What is kept</T></h2>
      <ul>
        <li><T>For the store's team: name, email address, role, and sign-in sessions (with the IP address and device they came from, to protect the account). Passwords are kept only as a secure one-way hash.</T></li>
        <li><T>For customers who open a ticket: their Discord user ID and display name, the messages and files posted in the ticket's channel, and the ticket's history (opened, claimed, closed).</T></li>
        <li><T>Orders the store records: what was sold, the price, and the payments and refunds it noted (amount, method, reference).</T></li>
        <li><T>A record of who did what in the store's GuildDesk (the audit log), and technical error records that hold no message content.</T></li>
      </ul>

      <h2><T>What is not kept</T></h2>
      <ul>
        <li><T>Card or bank details: GuildDesk never charges or moves money; payments are only noted.</T></li>
        <li><T>Messages outside ticket channels: the bot keeps only what is written in tickets.</T></li>
        <li><T>Readable passwords.</T></li>
      </ul>

      <h2><T>Who can see it</T></h2>
      <p>
        <T>The store's team, each according to their role. The GuildDesk team only to run the service and fix problems. Nothing is sold or shared for advertising.</T>
      </p>

      <h2><T>How long</T></h2>
      <ul>
        <li><T>Tickets, orders and team accounts: as long as the store uses GuildDesk.</T></li>
        <li><T>Ended sign-in sessions: removed 30 days after they expire.</T></li>
        <li><T>Technical error records: 30 days.</T></li>
        <li><T>Backups: replaced over time; the newest 14 daily copies are kept.</T></li>
      </ul>

      <h2><T>Your choices</T></h2>
      <ul>
        <li><T>To see, correct or delete what is kept about you, ask the store you talked to. The store asks the GuildDesk team for anything it can't do itself.</T></li>
        <li><T>Team members can change their email and password and sign out other devices in Settings.</T></li>
      </ul>

      <p><Link to="/login"><T>Back to sign in</T></Link></p>
    </main>
  );
}
