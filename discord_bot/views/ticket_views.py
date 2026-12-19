"""
Interactive views for the Ticket System: the panel posted in a support
channel, the modal collected when a member
opens a ticket, and the persistent per-ticket control view posted in the
resulting channel.

Every control-view callback resolves *which* ticket it's acting on via
GET /discord/tickets/by-channel/{channel_id} rather than embedding a
ticket id in each custom_id — this is what lets TicketControlView be a
single, stateless, globally-shared view (registered once at startup via
bot.add_view, per the design doc's persistence note) instead of one view
instance per ticket.

Staff-only actions (claim/unclaim/transfer/close) are gated by the roles
configured for the ticket's own category. Legacy tickets without a
category fail closed to guild administrators only.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord

from discord_bot.services.name_reporter import report_names
from discord_bot.services.api_client import TicketCategoryData
from discord_bot.services.ticket_channels import CLOSED_PREFIX, looks_closed, restore_reopened_channel
from discord_bot.utils.embeds import build_error_embed, build_status_embed
from discord_bot.utils.permissions import has_staff_role_permission

if TYPE_CHECKING:
    from discord_bot.client import GuildDeskBot

_logger = logging.getLogger("discord_bot.views.ticket_views")

# Small panels use buttons so opening a ticket remains one click. Larger
# panels use a paginated select; Discord limits each string select to 25
# options.
_MAX_PANEL_BUTTONS = 5
_MAX_SELECT_OPTIONS = 25

_PERMISSION_REQUIRED_MESSAGE = "You need a configured staff role (or 'Manage Server') to do that."


async def _category_staff_role_ids(
    bot: GuildDeskBot, discord_guild_id: str, category_id: str | None,
) -> list[str]:
    if category_id is None:
        return []
    result = await bot.api_client.list_ticket_categories(discord_guild_id=discord_guild_id)
    if not result.ok:
        return []
    for category in result.categories:
        if category.id == category_id:
            return list(category.staff_discord_role_ids)
    return []


class TicketFormModal(discord.ui.Modal):
    """One fixed field for Phase 1B — a per-category custom form
    (TicketTemplate) is a later-phase addition."""

    description = discord.ui.TextInput(
        label="What do you need help with?", style=discord.TextStyle.paragraph, max_length=1000,
    )

    def __init__(self, *, bot: GuildDeskBot, category: TicketCategoryData) -> None:
        super().__init__(title=f"New {category.name} Ticket"[:45])
        self._bot = bot
        self._category = category

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild

        # Private to the opener, the category's staff roles and the bot.
        participant = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True, attach_files=True,
        )
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: participant,
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True, embed_links=True,
                attach_files=True, manage_channels=True,
            ),
        }
        for role_id in self._category.staff_discord_role_ids:
            role = guild.get_role(int(role_id))
            if role is not None:  # a role deleted in Discord since the category was set up
                overwrites[role] = participant
        category_channel = guild.get_channel(int(self._category.discord_category_channel_id))
        try:
            channel = await guild.create_text_channel(
                name=f"{self._category.name}-{interaction.user.name}"[:100], category=category_channel,
                overwrites=overwrites,
            )
        except discord.Forbidden:
            # Seen on a real server: the ticket category was private and the bot wasn't in it.
            where = f"**{category_channel.name}**" if category_channel is not None else "the ticket category"
            await interaction.followup.send(
                embed=build_error_embed(
                    title="Could not open ticket",
                    description=(
                        f"I don't have access to {where}. A server admin needs to add the bot to that "
                        "category (Edit Category → Permissions → Add members or roles) and make sure it "
                        "has Manage Channels."
                    ),
                ),
                ephemeral=True,
            )
            _logger.warning("ticket_channel_creation_forbidden", extra={"category_id": self._category.id})
            return
        except discord.HTTPException:
            await interaction.followup.send(
                embed=build_error_embed(
                    title="Could not open ticket",
                    description="Discord wouldn't let me create a channel for this ticket. Please tell a staff member.",
                ),
                ephemeral=True,
            )
            _logger.warning("ticket_channel_creation_failed", exc_info=True)
            return

        await report_names(getattr(self._bot, "name_reporter", None), interaction.guild, interaction.user)
        result = await self._bot.api_client.create_ticket(
            discord_guild_id=str(guild.id), discord_channel_id=str(channel.id),
            category_id=self._category.id,
            title=f"{self._category.name}: {self.description.value}"[:200],
            opener_discord_user_id=str(interaction.user.id),
        )
        if not result.ok:
            await channel.delete(reason="Ticket creation failed on the backend")
            await interaction.followup.send(
                embed=build_error_embed(title="Could not open ticket", description=result.error_message or "Unknown error")
            )
            return

        archived = await self._bot.api_client.add_ticket_message_by_channel(
            discord_channel_id=str(channel.id),
            body=self.description.value,
            author_discord_user_id=str(interaction.user.id),
            discord_message_id=f"interaction:{interaction.id}",
        )
        if not archived.ok:
            _logger.warning(
                "ticket_initial_message_archive_failed",
                extra={
                    "ticket_id": result.ticket.id,
                    "discord_channel_id": str(channel.id),
                    "reason": archived.error_message,
                },
            )

        embed = build_status_embed(
            title=f"Ticket #{result.ticket.ticket_number}", healthy=True, description=self.description.value,
        )
        # Ping the category's staff roles so the team hears about the new ticket (only roles, never @everyone).
        staff_roles = [r for r in (guild.get_role(int(i)) for i in self._category.staff_discord_role_ids) if r is not None]
        await channel.send(
            content=" ".join(role.mention for role in staff_roles) or None,
            embed=embed,
            view=TicketControlView(bot=self._bot),
            allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=staff_roles),
        )
        await interaction.followup.send(f"Your ticket has been created: {channel.mention}")


# --- The ticket panel ---------------------------------------------------------------------
#
# Every panel component has a fixed custom_id that carries what it needs (the category id, or
# the page to show) and is a DynamicItem registered once at startup (client.setup_hook). So a
# panel posted once keeps working after the bot restarts or is updated: a click is rebuilt
# from its custom_id and the category is looked up again from the API, which also means a
# renamed or deactivated category is never opened from a stale panel.

_PANEL_PREFIX = "gd_panel"


async def _active_categories(interaction: discord.Interaction) -> list[TicketCategoryData] | None:
    """The guild's current ticket categories, or None (and an ephemeral error) if the API failed."""
    result = await interaction.client.api_client.list_ticket_categories(discord_guild_id=str(interaction.guild.id))
    if not result.ok:
        await interaction.response.send_message(
            embed=build_error_embed(title="Could not open ticket", description=result.error_message or "Unknown error"),
            ephemeral=True,
        )
        return None
    return result.categories


async def _open_form(interaction: discord.Interaction, category_id: str) -> None:
    categories = await _active_categories(interaction)
    if categories is None:
        return
    category = next((c for c in categories if c.id == category_id), None)
    if category is None:
        await interaction.response.send_message(
            embed=build_error_embed(
                title="Category not available",
                description="This ticket category was removed. Ask a server admin to post the panel again.",
            ),
            ephemeral=True,
        )
        return
    await interaction.response.send_modal(TicketFormModal(bot=interaction.client, category=category))


class PanelCategoryButton(
    discord.ui.DynamicItem[discord.ui.Button], template=_PANEL_PREFIX + r":cat:(?P<category_id>[A-Za-z0-9-]{1,64})"
):
    def __init__(self, category_id: str, *, label: str = "Open a ticket") -> None:
        super().__init__(
            discord.ui.Button(
                label=label[:80], style=discord.ButtonStyle.primary, custom_id=f"{_PANEL_PREFIX}:cat:{category_id}",
            )
        )
        self.category_id = category_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001, ANN206 - discord.py signature
        return cls(match["category_id"], label=item.label or "Open a ticket")

    async def callback(self, interaction: discord.Interaction) -> None:
        await _open_form(interaction, self.category_id)


class PanelCategorySelect(
    discord.ui.DynamicItem[discord.ui.Select], template=_PANEL_PREFIX + r":pick:(?P<page>\d{1,4})"
):
    def __init__(self, page: int, *, categories: list[TicketCategoryData] | None = None, total_pages: int = 1) -> None:
        page_start = page * _MAX_SELECT_OPTIONS
        options = [
            discord.SelectOption(label=category.name[:100], value=category.id)
            for category in (categories or [])[page_start : page_start + _MAX_SELECT_OPTIONS]
        ] or [discord.SelectOption(label="-", value="-")]
        placeholder = "Choose a ticket category"
        if total_pages > 1:
            placeholder = f"{placeholder} (page {page + 1}/{total_pages})"
        super().__init__(
            discord.ui.Select(
                placeholder=placeholder, options=options, row=0, custom_id=f"{_PANEL_PREFIX}:pick:{page}",
            )
        )
        self.page = page

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001, ANN206 - discord.py signature
        return cls(int(match["page"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        values = (interaction.data or {}).get("values") or self.item.values
        await _open_form(interaction, str(values[0]))


class PanelPageButton(
    discord.ui.DynamicItem[discord.ui.Button], template=_PANEL_PREFIX + r":page:(?P<way>prev|next):(?P<page>-?\d{1,4})"
):
    def __init__(self, way: str, page: int, *, disabled: bool = False) -> None:
        super().__init__(
            discord.ui.Button(
                label="Previous" if way == "prev" else "Next", style=discord.ButtonStyle.secondary, row=1,
                disabled=disabled, custom_id=f"{_PANEL_PREFIX}:page:{way}:{page}",
            )
        )
        self.page = page

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001, ANN206 - discord.py signature
        return cls(match["way"], int(match["page"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        categories = await _active_categories(interaction)
        if categories is None:
            return
        view = TicketPanelView(bot=interaction.client, categories=categories)
        view.show_page(self.page)
        await interaction.response.edit_message(view=view)
        keep_panel_items_registered(interaction.client)


PANEL_DYNAMIC_ITEMS = (PanelCategoryButton, PanelCategorySelect, PanelPageButton)


def keep_panel_items_registered(client: discord.Client) -> None:
    """discord.py drops a view's DynamicItem patterns when that view is replaced or removed,
    which would also stop every other panel: register them again after each panel send/edit."""
    client.add_dynamic_items(*PANEL_DYNAMIC_ITEMS)


class TicketPanelView(discord.ui.View):
    """The panel's components. They are DynamicItems (see above), so the panel survives bot
    restarts: there is no need to post it again after an update."""

    def __init__(self, *, bot: GuildDeskBot, categories: list[TicketCategoryData]) -> None:
        super().__init__(timeout=None)
        self._bot = bot
        self._categories = categories
        if len(categories) <= _MAX_PANEL_BUTTONS:
            for category in categories:
                self.add_item(PanelCategoryButton(category.id, label=category.name))
            return
        self.show_page(0)

    def show_page(self, page: int) -> None:
        total_pages = (len(self._categories) + _MAX_SELECT_OPTIONS - 1) // _MAX_SELECT_OPTIONS
        page = min(max(page, 0), total_pages - 1)
        self.clear_items()
        self.add_item(PanelCategorySelect(page, categories=self._categories, total_pages=total_pages))
        if total_pages > 1:
            self.add_item(PanelPageButton("prev", page - 1, disabled=page == 0))
            self.add_item(PanelPageButton("next", page + 1, disabled=page == total_pages - 1))


class TicketTransferSelectView(discord.ui.View):
    """Ephemeral, short-lived view shown after pressing "Transfer" —
    Discord buttons can't take arbitrary parameters, so picking the new
    claimant needs its own small interaction step."""

    def __init__(self, *, bot: GuildDeskBot, ticket_id: str, timeout: float | None = 60.0) -> None:
        super().__init__(timeout=timeout)
        self._bot = bot
        self._ticket_id = ticket_id

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Select the new claimant")
    async def select_user(self, interaction: discord.Interaction, select: discord.ui.UserSelect) -> None:
        new_claimant = select.values[0]
        await report_names(getattr(self._bot, "name_reporter", None), interaction.guild, interaction.user, new_claimant)
        result = await self._bot.api_client.transfer_ticket(
            ticket_id=self._ticket_id, new_claimant_discord_user_id=str(new_claimant.id),
        )
        for item in self.children:
            item.disabled = True
        if not result.ok:
            await interaction.response.edit_message(
                content=None, embed=build_error_embed(title="Transfer failed", description=result.error_message or "Unknown error"),
                view=self,
            )
            return
        await interaction.response.edit_message(
            content=None,
            embed=build_status_embed(title="Ticket transferred", healthy=True, description=f"Now claimed by {new_claimant.mention}."),
            view=self,
        )




async def _mark_closed_channel(interaction: discord.Interaction) -> tuple[bool, bool]:
    """After a close the channel stays (staff keep the history). It is renamed closed-<name>,
    which needs only Manage Channels. If the server also gave the bot Manage Roles, members are
    made read-only too; the invite deliberately doesn't ask for it, so otherwise the bot answers
    anyone who writes in a closed ticket (see TicketSyncService). Returns (renamed, locked)."""
    channel = interaction.channel
    if not isinstance(channel, discord.TextChannel):
        return False, False
    renamed = channel.name.startswith(CLOSED_PREFIX)
    if not renamed:
        try:
            await channel.edit(name=f"{CLOSED_PREFIX}{channel.name}"[:100], reason="GuildDesk ticket closed")
            renamed = True
        except discord.HTTPException:
            _logger.warning("ticket_channel_rename_failed", exc_info=True)
    me = channel.guild.me
    if not channel.permissions_for(me).manage_roles:
        return renamed, False
    overwrites = dict(channel.overwrites)
    for target, overwrite in overwrites.items():
        if isinstance(target, discord.Member) and target != me:
            overwrite.update(send_messages=False, attach_files=False, add_reactions=False)
    try:
        await channel.edit(overwrites=overwrites, reason="GuildDesk ticket closed")
    except discord.HTTPException:
        _logger.warning("ticket_channel_lock_failed", exc_info=True)
        return renamed, False
    return renamed, True


class TicketControlView(discord.ui.View):
    """Persistent — registered once at bot startup (client.py's
    setup_hook calls bot.add_view(TicketControlView(bot))) and sent fresh
    into every new ticket channel; both instances handle interactions for
    every ticket channel identically since no per-ticket state is held
    here."""

    def __init__(self, *, bot: GuildDeskBot) -> None:
        super().__init__(timeout=None)
        self._bot = bot

    async def _resolve_ticket(self, interaction: discord.Interaction):
        result = await self._bot.api_client.get_ticket_by_channel(discord_channel_id=str(interaction.channel_id))
        if not result.ok:
            await interaction.response.send_message(
                embed=build_error_embed(title="Ticket not found", description=result.error_message or "Unknown error"),
                ephemeral=True,
            )
            return None
        return result.ticket

    async def _assert_staff(self, interaction: discord.Interaction, *, category_id: str | None) -> bool:
        staff_role_ids = await _category_staff_role_ids(
            self._bot, str(interaction.guild.id), category_id,
        )
        if has_staff_role_permission(interaction, staff_role_ids):
            return True
        await interaction.response.send_message(
            embed=build_error_embed(title="Permission required", description=_PERMISSION_REQUIRED_MESSAGE),
            ephemeral=True,
        )
        return False

    @discord.ui.button(label="Claim", style=discord.ButtonStyle.success, custom_id="ticket_control:claim")
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = await self._resolve_ticket(interaction)
        if ticket is None:
            return
        if not await self._assert_staff(interaction, category_id=ticket.category_id):
            return
        await report_names(getattr(self._bot, "name_reporter", None), interaction.guild, interaction.user)
        result = await self._bot.api_client.claim_ticket(
            ticket_id=ticket.id, claimant_discord_user_id=str(interaction.user.id)
        )
        if not result.ok:
            await interaction.response.send_message(
                embed=build_error_embed(title="Claim failed", description=result.error_message or "Unknown error"),
                ephemeral=True,
            )
            return
        await interaction.response.send_message(f"🎫 Claimed by {interaction.user.mention}.")

    @discord.ui.button(label="Unclaim", style=discord.ButtonStyle.secondary, custom_id="ticket_control:unclaim")
    async def unclaim(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = await self._resolve_ticket(interaction)
        if ticket is None:
            return
        if not await self._assert_staff(interaction, category_id=ticket.category_id):
            return
        result = await self._bot.api_client.unclaim_ticket(ticket_id=ticket.id)
        if not result.ok:
            await interaction.response.send_message(
                embed=build_error_embed(title="Unclaim failed", description=result.error_message or "Unknown error"),
                ephemeral=True,
            )
            return
        await interaction.response.send_message("🔓 Ticket unclaimed.")

    @discord.ui.button(label="Transfer", style=discord.ButtonStyle.primary, custom_id="ticket_control:transfer")
    async def transfer(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = await self._resolve_ticket(interaction)
        if ticket is None:
            return
        if not await self._assert_staff(interaction, category_id=ticket.category_id):
            return
        await interaction.response.send_message(
            "Select the new claimant:", view=TicketTransferSelectView(bot=self._bot, ticket_id=ticket.id),
            ephemeral=True,
        )

    @discord.ui.button(label="Resolve", style=discord.ButtonStyle.success, custom_id="ticket_control:resolve", row=1)
    async def resolve(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = await self._resolve_ticket(interaction)
        if ticket is None:
            return
        if not await self._assert_staff(interaction, category_id=ticket.category_id):
            return
        await report_names(getattr(self._bot, "name_reporter", None), interaction.guild, interaction.user)
        result = await self._bot.api_client.resolve_ticket(
            ticket_id=ticket.id, resolved_by_discord_user_id=str(interaction.user.id)
        )
        if not result.ok:
            await interaction.response.send_message(
                embed=build_error_embed(title="Resolve failed", description=result.error_message or "Unknown error"),
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            embed=build_status_embed(
                title="Ticket resolved", healthy=True,
                description="Marked as solved. Reply here if you still need help; staff can reopen or close it.",
            ),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @discord.ui.button(label="Reopen", style=discord.ButtonStyle.secondary, custom_id="ticket_control:reopen", row=1)
    async def reopen(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = await self._resolve_ticket(interaction)
        if ticket is None:
            return
        if not await self._assert_staff(interaction, category_id=ticket.category_id):
            return
        result = await self._bot.api_client.reopen_ticket(ticket_id=ticket.id)
        if not result.ok:
            await interaction.response.send_message(
                embed=build_error_embed(title="Reopen failed", description=result.error_message or "Unknown error"),
                ephemeral=True,
            )
            return
        await interaction.response.send_message("↩️ Ticket reopened.")
        # A closed ticket (pressed in its closed-… channel): put the channel back.
        channel = interaction.channel
        if isinstance(channel, discord.TextChannel) and looks_closed(channel):
            if not await restore_reopened_channel(channel):
                await interaction.followup.send(
                    "Reopened, but I couldn't rename this channel back (missing Manage Channels?).", ephemeral=True,
                )
            sync = getattr(self._bot, "ticket_sync", None)
            if sync is not None:
                sync.forget_closed_notice(channel.id)

    @discord.ui.button(label="Close", style=discord.ButtonStyle.danger, custom_id="ticket_control:close")
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = await self._resolve_ticket(interaction)
        if ticket is None:
            return
        if not await self._assert_staff(interaction, category_id=ticket.category_id):
            return
        await report_names(getattr(self._bot, "name_reporter", None), interaction.guild, interaction.user)
        result = await self._bot.api_client.close_ticket(
            ticket_id=ticket.id, closed_by_discord_user_id=str(interaction.user.id)
        )
        if not result.ok:
            await interaction.response.send_message(
                embed=build_error_embed(title="Close failed", description=result.error_message or "Unknown error"),
                ephemeral=True,
            )
            return
        # Answer first: renaming a channel can wait on Discord's rate limit.
        await interaction.response.send_message(
            embed=build_status_embed(
                title="Ticket closed", healthy=True,
                description="This ticket has been closed. To get more help, open a new ticket.",
            )
        )
        renamed, locked = await _mark_closed_channel(interaction)
        if not renamed:
            await interaction.followup.send(
                "I couldn't rename this channel (missing Manage Channels?). The ticket is closed anyway.",
                ephemeral=True,
            )
        elif not locked:
            await interaction.followup.send(
                "Closed. Members can still type here; I'll tell them the ticket is closed. To make closed "
                "tickets read-only, give the bot the Manage Roles permission (optional).",
                ephemeral=True,
            )
