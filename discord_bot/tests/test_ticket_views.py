from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import discord

from discord_bot.services.api_client import (
    TicketCategoriesResult,
    TicketCategoryData,
    TicketData,
    TicketMessageResult,
    TicketResult,
)
from discord_bot.views.ticket_views import (
    TicketControlView,
    TicketFormModal,
    PanelCategoryButton,
    PanelCategorySelect,
    PanelPageButton,
    TicketPanelView,
    TicketTransferSelectView,
)


def _bot() -> MagicMock:
    bot = MagicMock()
    bot.api_client = MagicMock()
    bot.api_client.list_ticket_categories = AsyncMock(
        return_value=TicketCategoriesResult(ok=True, categories=[])
    )
    bot.api_client.create_ticket = AsyncMock()
    bot.api_client.add_ticket_message_by_channel = AsyncMock(
        return_value=TicketMessageResult(ok=True)
    )
    bot.api_client.get_ticket_by_channel = AsyncMock()
    bot.api_client.claim_ticket = AsyncMock()
    bot.api_client.unclaim_ticket = AsyncMock()
    bot.api_client.transfer_ticket = AsyncMock()
    bot.api_client.close_ticket = AsyncMock()
    return bot


def _ticket(
    status: str = "open", claimed_by: str | None = None, category_id: str | None = "category-1",
) -> TicketData:
    return TicketData(
        id="ticket-1", ticket_number=1, discord_channel_id="222", title="Help", status=status,
        claimed_by_discord_user_id=claimed_by, category_id=category_id,
    )


def _interaction(*, channel_id: int = 222, guild_id: int = 111, user_id: int = 999) -> discord.Interaction:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.channel_id = channel_id
    interaction.guild = MagicMock(spec=discord.Guild)
    interaction.guild.id = guild_id
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.id = user_id
    interaction.id = 888
    interaction.response = AsyncMock()
    interaction.followup = AsyncMock()
    return interaction


def _categories(n: int) -> list[TicketCategoryData]:
    return [TicketCategoryData(id=f"cat-{i}", name=f"Cat{i}", discord_category_channel_id="10") for i in range(n)]


def _panel_interaction(bot, categories) -> discord.Interaction:
    bot.api_client.list_ticket_categories = AsyncMock(
        return_value=TicketCategoriesResult(ok=True, categories=categories)
    )
    interaction = _interaction()
    interaction.client = bot
    interaction.data = {}
    return interaction


async def test_panel_view_builds_one_button_per_category_with_fixed_ids() -> None:
    categories = [
        TicketCategoryData(id="1", name="Billing", discord_category_channel_id="10"),
        TicketCategoryData(id="2", name="Technical", discord_category_channel_id="11"),
    ]

    view = TicketPanelView(bot=_bot(), categories=categories)

    assert [item.item.label for item in view.children] == ["Billing", "Technical"]
    assert [item.custom_id for item in view.children] == ["gd_panel:cat:1", "gd_panel:cat:2"]


async def test_panel_view_uses_a_select_for_more_than_five_categories() -> None:
    view = TicketPanelView(bot=_bot(), categories=_categories(8))

    assert len(view.children) == 1
    select = view.children[0].item
    assert isinstance(select, discord.ui.Select)
    assert [option.label for option in select.options] == [f"Cat{i}" for i in range(8)]
    assert [option.value for option in select.options] == [f"cat-{i}" for i in range(8)]


async def test_panel_select_opens_the_chosen_category_form_after_a_restart() -> None:
    """The click is rebuilt from the custom_id alone (as after a restart) and the category is
    looked up again from the API."""
    bot = _bot()
    interaction = _panel_interaction(bot, _categories(30))
    interaction.data = {"values": ["cat-29"]}
    select = await PanelCategorySelect.from_custom_id(interaction, MagicMock(), {"page": "1"})

    await select.callback(interaction)

    modal = interaction.response.send_modal.call_args[0][0]
    assert isinstance(modal, TicketFormModal)
    assert modal._category.name == "Cat29"


async def test_panel_select_paginates_beyond_discords_option_limit() -> None:
    bot = _bot()
    view = TicketPanelView(bot=bot, categories=_categories(30))
    assert len(view.children[0].item.options) == 25
    next_button = next(item for item in view.children if getattr(item.item, "label", None) == "Next")
    assert next_button.custom_id == "gd_panel:page:next:1"
    interaction = _panel_interaction(bot, _categories(30))

    rebuilt = await PanelPageButton.from_custom_id(interaction, MagicMock(), {"way": "next", "page": "1"})
    await rebuilt.callback(interaction)

    new_view = interaction.response.edit_message.call_args.kwargs["view"]
    assert [o.label for o in new_view.children[0].item.options] == [f"Cat{i}" for i in range(25, 30)]


async def test_category_button_opens_the_form_modal_after_a_restart() -> None:
    bot = _bot()
    interaction = _panel_interaction(bot, [TicketCategoryData(id="1", name="Billing", discord_category_channel_id="10")])
    item = MagicMock(label="Billing")
    button = await PanelCategoryButton.from_custom_id(interaction, item, {"category_id": "1"})

    await button.callback(interaction)

    modal = interaction.response.send_modal.call_args[0][0]
    assert isinstance(modal, TicketFormModal)
    assert modal._category.name == "Billing"


async def test_a_removed_category_explains_instead_of_opening_a_form() -> None:
    bot = _bot()
    interaction = _panel_interaction(bot, [])
    button = await PanelCategoryButton.from_custom_id(interaction, MagicMock(label="Old"), {"category_id": "gone"})

    await button.callback(interaction)

    interaction.response.send_modal.assert_not_awaited()
    assert interaction.response.send_message.call_args.kwargs["embed"].title == "Category not available"


def test_panel_custom_ids_match_their_own_templates() -> None:
    for item in (*TicketPanelView(bot=_bot(), categories=_categories(2)).children,
                 *TicketPanelView(bot=_bot(), categories=_categories(30)).children):
        assert type(item).__discord_ui_compiled_template__.fullmatch(item.custom_id), item.custom_id


async def test_form_modal_creates_a_channel_and_ticket_on_submit() -> None:
    bot = _bot()
    bot.api_client.create_ticket.return_value = TicketResult(ok=True, ticket=_ticket())
    category = TicketCategoryData(id="1", name="Billing", discord_category_channel_id="10")
    modal = TicketFormModal(bot=bot, category=category)
    modal.description._value = "My billing issue"

    interaction = _interaction()
    interaction.guild.get_channel.return_value = None
    created_channel = MagicMock(mention="#billing-user")
    created_channel.id = 222
    created_channel.send = AsyncMock()
    interaction.guild.create_text_channel = AsyncMock(return_value=created_channel)

    await modal.on_submit(interaction)

    interaction.guild.create_text_channel.assert_awaited_once()
    bot.api_client.create_ticket.assert_awaited_once()
    assert bot.api_client.create_ticket.call_args.kwargs["category_id"] == "1"
    bot.api_client.add_ticket_message_by_channel.assert_awaited_once_with(
        discord_channel_id="222",
        body="My billing issue",
        author_discord_user_id="999",
        discord_message_id="interaction:888",
    )
    created_channel.send.assert_awaited_once()
    interaction.followup.send.assert_awaited()


async def test_the_ticket_channel_is_private_to_the_opener_staff_roles_and_the_bot() -> None:
    bot = _bot()
    bot.api_client.create_ticket.return_value = TicketResult(ok=True, ticket=_ticket())
    category = TicketCategoryData(id="1", name="Billing", discord_category_channel_id="10",
                                  staff_discord_role_ids=["700", "701"])
    modal = TicketFormModal(bot=bot, category=category)
    modal.description._value = "Help"
    interaction = _interaction()
    interaction.guild.get_channel.return_value = None
    staff = MagicMock(name="staff-role", mention="<@&700>")
    interaction.guild.get_role = MagicMock(side_effect=lambda rid: staff if rid == 700 else None)  # 701 was deleted
    created = MagicMock(mention="#billing-user")
    created.id = 222
    created.send = AsyncMock()
    interaction.guild.create_text_channel = AsyncMock(return_value=created)

    await modal.on_submit(interaction)

    overwrites = interaction.guild.create_text_channel.call_args.kwargs["overwrites"]
    assert overwrites[interaction.guild.default_role].view_channel is False
    for who in (interaction.user, staff, interaction.guild.me):
        assert overwrites[who].view_channel is True and overwrites[who].send_messages is True
        assert overwrites[who].read_message_history is True and overwrites[who].attach_files is True
    assert len(overwrites) == 4  # everyone, opener, the one existing staff role, the bot


async def test_a_new_ticket_pings_its_staff_roles_and_nobody_else() -> None:
    bot = _bot()
    bot.api_client.create_ticket.return_value = TicketResult(ok=True, ticket=_ticket())
    category = TicketCategoryData(id="1", name="Billing", discord_category_channel_id="10",
                                  staff_discord_role_ids=["700", "701"])
    modal = TicketFormModal(bot=bot, category=category)
    modal.description._value = "Help"
    interaction = _interaction()
    interaction.guild.get_channel.return_value = None
    staff = MagicMock(mention="<@&700>")
    interaction.guild.get_role = MagicMock(side_effect=lambda rid: staff if rid == 700 else None)  # 701 was deleted
    created = MagicMock(mention="#billing-user")
    created.id = 222
    created.send = AsyncMock()
    interaction.guild.create_text_channel = AsyncMock(return_value=created)

    await modal.on_submit(interaction)

    kwargs = created.send.call_args.kwargs
    assert kwargs["content"] == "<@&700>"
    allowed = kwargs["allowed_mentions"]
    assert allowed.everyone is False and allowed.users is False and allowed.roles == [staff]


async def test_a_category_without_staff_roles_pings_nobody() -> None:
    bot = _bot()
    bot.api_client.create_ticket.return_value = TicketResult(ok=True, ticket=_ticket())
    modal = TicketFormModal(bot=bot, category=TicketCategoryData(id="1", name="Billing", discord_category_channel_id="10"))
    modal.description._value = "Help"
    interaction = _interaction()
    interaction.guild.get_channel.return_value = None
    created = MagicMock(mention="#billing-user")
    created.id = 222
    created.send = AsyncMock()
    interaction.guild.create_text_channel = AsyncMock(return_value=created)

    await modal.on_submit(interaction)

    kwargs = created.send.call_args.kwargs
    assert kwargs["content"] is None and kwargs["allowed_mentions"].roles == []


async def test_form_modal_shows_a_friendly_error_when_channel_creation_fails() -> None:
    """Regression test: a Discord-side failure creating the ticket channel
    used to propagate uncaught, surfacing Discord's generic "This
    interaction failed" instead of a clean error embed."""
    bot = _bot()
    category = TicketCategoryData(id="1", name="Billing", discord_category_channel_id="10")
    modal = TicketFormModal(bot=bot, category=category)
    modal.description._value = "My billing issue"

    interaction = _interaction()
    interaction.guild.get_channel.return_value = None
    interaction.guild.create_text_channel = AsyncMock(
        side_effect=discord.HTTPException(MagicMock(status=403), "Missing Permissions")
    )

    await modal.on_submit(interaction)

    interaction.followup.send.assert_awaited_once()
    _, kwargs = interaction.followup.send.call_args
    assert kwargs["embed"].title == "Could not open ticket"
    bot.api_client.create_ticket.assert_not_awaited()


async def test_form_modal_deletes_the_channel_if_ticket_creation_fails() -> None:
    bot = _bot()
    bot.api_client.create_ticket.return_value = TicketResult(ok=False, error_message="Something went wrong")
    category = TicketCategoryData(id="1", name="Billing", discord_category_channel_id="10")
    modal = TicketFormModal(bot=bot, category=category)
    modal.description._value = "My billing issue"

    interaction = _interaction()
    interaction.guild.get_channel.return_value = None
    channel = MagicMock()
    channel.delete = AsyncMock()
    interaction.guild.create_text_channel = AsyncMock(return_value=channel)

    await modal.on_submit(interaction)

    channel.delete.assert_awaited_once()


async def test_control_view_claim_rejects_a_non_staff_member() -> None:
    bot = _bot()
    bot.api_client.get_ticket_by_channel.return_value = TicketResult(ok=True, ticket=_ticket())
    view = TicketControlView(bot=bot)
    interaction = _interaction()

    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=False):
        await view.claim.callback(interaction)

    interaction.response.send_message.assert_awaited_once()
    bot.api_client.claim_ticket.assert_not_awaited()


async def test_control_view_checks_only_the_tickets_category_roles() -> None:
    bot = _bot()
    bot.api_client.get_ticket_by_channel.return_value = TicketResult(
        ok=True, ticket=_ticket(category_id="billing"),
    )
    bot.api_client.list_ticket_categories.return_value = TicketCategoriesResult(
        ok=True,
        categories=[
            TicketCategoryData(
                id="billing", name="Billing", discord_category_channel_id="10",
                staff_discord_role_ids=["billing-staff"],
            ),
            TicketCategoryData(
                id="technical", name="Technical", discord_category_channel_id="11",
                staff_discord_role_ids=["technical-staff"],
            ),
        ],
    )
    view = TicketControlView(bot=bot)
    interaction = _interaction()

    with patch(
        "discord_bot.views.ticket_views.has_staff_role_permission", return_value=False,
    ) as permission_check:
        await view.claim.callback(interaction)

    permission_check.assert_called_once_with(interaction, ["billing-staff"])
    bot.api_client.claim_ticket.assert_not_awaited()


async def test_control_view_legacy_ticket_fails_closed_to_guild_admin_only() -> None:
    bot = _bot()
    bot.api_client.get_ticket_by_channel.return_value = TicketResult(
        ok=True, ticket=_ticket(category_id=None),
    )
    view = TicketControlView(bot=bot)
    interaction = _interaction()

    with patch(
        "discord_bot.views.ticket_views.has_staff_role_permission", return_value=False,
    ) as permission_check:
        await view.close.callback(interaction)

    permission_check.assert_called_once_with(interaction, [])
    bot.api_client.close_ticket.assert_not_awaited()


async def test_control_view_claim_succeeds_for_a_staff_member() -> None:
    bot = _bot()
    bot.api_client.get_ticket_by_channel.return_value = TicketResult(ok=True, ticket=_ticket())
    bot.api_client.list_ticket_categories.return_value = TicketCategoriesResult(
        ok=True,
        categories=[
            TicketCategoryData(
                id="category-1", name="Billing", discord_category_channel_id="10",
                staff_discord_role_ids=["billing-staff"],
            )
        ],
    )
    bot.api_client.claim_ticket.return_value = TicketResult(ok=True, ticket=_ticket(status="claimed", claimed_by="999"))
    view = TicketControlView(bot=bot)
    interaction = _interaction()

    with patch(
        "discord_bot.views.ticket_views.has_staff_role_permission", return_value=True,
    ) as permission_check:
        await view.claim.callback(interaction)

    permission_check.assert_called_once_with(interaction, ["billing-staff"])
    bot.api_client.claim_ticket.assert_awaited_once_with(ticket_id="ticket-1", claimant_discord_user_id="999")
    interaction.response.send_message.assert_awaited_once()


async def test_control_view_unclaim_succeeds_for_a_staff_member() -> None:
    bot = _bot()
    bot.api_client.get_ticket_by_channel.return_value = TicketResult(ok=True, ticket=_ticket(status="claimed", claimed_by="999"))
    bot.api_client.unclaim_ticket.return_value = TicketResult(ok=True, ticket=_ticket())
    view = TicketControlView(bot=bot)
    interaction = _interaction()

    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=True):
        await view.unclaim.callback(interaction)

    bot.api_client.unclaim_ticket.assert_awaited_once_with(ticket_id="ticket-1")


async def test_control_view_close_succeeds_for_a_staff_member() -> None:
    bot = _bot()
    bot.api_client.get_ticket_by_channel.return_value = TicketResult(ok=True, ticket=_ticket())
    bot.api_client.close_ticket.return_value = TicketResult(ok=True, ticket=_ticket(status="closed"))
    view = TicketControlView(bot=bot)
    interaction = _interaction()

    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=True):
        await view.close.callback(interaction)

    bot.api_client.close_ticket.assert_awaited_once_with(ticket_id="ticket-1", closed_by_discord_user_id="999")


async def test_control_view_transfer_opens_a_user_select() -> None:
    bot = _bot()
    bot.api_client.get_ticket_by_channel.return_value = TicketResult(ok=True, ticket=_ticket(status="claimed", claimed_by="777"))
    view = TicketControlView(bot=bot)
    interaction = _interaction()

    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=True):
        await view.transfer.callback(interaction)

    interaction.response.send_message.assert_awaited_once()
    _, kwargs = interaction.response.send_message.call_args
    assert isinstance(kwargs["view"], TicketTransferSelectView)


async def test_transfer_select_view_calls_transfer_ticket() -> None:
    bot = _bot()
    bot.api_client.transfer_ticket.return_value = TicketResult(ok=True, ticket=_ticket(status="claimed", claimed_by="888"))
    view = TicketTransferSelectView(bot=bot, ticket_id="ticket-1")
    select = view.children[0]
    new_claimant = MagicMock()
    new_claimant.id = 888
    new_claimant.mention = "<@888>"
    select._values = [new_claimant]

    interaction = _interaction()
    await select.callback(interaction)

    bot.api_client.transfer_ticket.assert_awaited_once_with(ticket_id="ticket-1", new_claimant_discord_user_id="888")
    interaction.response.edit_message.assert_awaited_once()


async def test_form_modal_explains_when_the_bot_cannot_see_the_ticket_category() -> None:
    """Seen on a real server: a private category the bot isn't in. The person is told what to
    change instead of a generic error."""
    bot = _bot()
    category = TicketCategoryData(id="1", name="Billing", discord_category_channel_id="10")
    modal = TicketFormModal(bot=bot, category=category)
    modal.description._value = "Help"
    interaction = _interaction()
    category_channel = MagicMock()
    category_channel.name = "OPEN TICKETS"
    interaction.guild.get_channel.return_value = category_channel
    interaction.guild.create_text_channel = AsyncMock(
        side_effect=discord.Forbidden(MagicMock(status=403), "Missing Access")
    )

    await modal.on_submit(interaction)

    embed = interaction.followup.send.call_args.kwargs["embed"]
    assert "OPEN TICKETS" in embed.description and "Add members or roles" in embed.description
    assert interaction.followup.send.call_args.kwargs["ephemeral"] is True
    bot.api_client.create_ticket.assert_not_awaited()


async def test_control_view_resolve_and_reopen_for_staff() -> None:
    bot = _bot()
    bot.api_client.get_ticket_by_channel.return_value = TicketResult(ok=True, ticket=_ticket(status="claimed", claimed_by="777"))
    bot.api_client.resolve_ticket = AsyncMock(return_value=TicketResult(ok=True, ticket=_ticket(status="resolved")))
    bot.api_client.reopen_ticket = AsyncMock(return_value=TicketResult(ok=True, ticket=_ticket(status="claimed")))
    view = TicketControlView(bot=bot)

    interaction = _interaction()
    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=True):
        await view.resolve.callback(interaction)
    bot.api_client.resolve_ticket.assert_awaited_once_with(ticket_id="ticket-1", resolved_by_discord_user_id="999")
    assert interaction.response.send_message.call_args.kwargs["embed"].title == "Ticket resolved"

    interaction = _interaction()
    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=True):
        await view.reopen.callback(interaction)
    bot.api_client.reopen_ticket.assert_awaited_once_with(ticket_id="ticket-1")


async def test_control_view_resolve_is_staff_only_and_explains_failures() -> None:
    bot = _bot()
    bot.api_client.get_ticket_by_channel.return_value = TicketResult(ok=True, ticket=_ticket())
    bot.api_client.resolve_ticket = AsyncMock(return_value=TicketResult(ok=False, error_message="Cannot transition"))
    view = TicketControlView(bot=bot)

    interaction = _interaction()
    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=False):
        await view.resolve.callback(interaction)
    bot.api_client.resolve_ticket.assert_not_awaited()

    interaction = _interaction()
    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=True):
        await view.resolve.callback(interaction)
    assert interaction.response.send_message.call_args.kwargs["embed"].title == "Resolve failed"


def test_control_view_has_six_buttons_in_two_rows() -> None:
    view = TicketControlView(bot=_bot())
    labels = [c.label for c in view.children]
    assert labels == ["Claim", "Unclaim", "Transfer", "Resolve", "Reopen", "Close"] or sorted(labels) == sorted(
        ["Claim", "Unclaim", "Transfer", "Resolve", "Reopen", "Close"])
    assert {c.custom_id for c in view.children} >= {"ticket_control:resolve", "ticket_control:reopen"}


def _closing(bot, *, name: str, can_manage_roles: bool, overwrites: dict | None = None, rename_fails: bool = False):
    bot.api_client.get_ticket_by_channel.return_value = TicketResult(ok=True, ticket=_ticket())
    bot.api_client.close_ticket.return_value = TicketResult(ok=True, ticket=_ticket(status="closed"))
    interaction = _interaction()
    channel = MagicMock(spec=discord.TextChannel)
    channel.name = name
    channel.guild = MagicMock()
    channel.permissions_for = MagicMock(return_value=MagicMock(manage_roles=can_manage_roles))
    channel.overwrites = overwrites or {}
    error = discord.Forbidden(MagicMock(status=403), "no")
    channel.edit = AsyncMock(side_effect=error if rename_fails else None)
    interaction.channel = channel
    return interaction, channel


async def test_close_renames_the_channel_and_without_manage_roles_explains_instead_of_locking() -> None:
    bot = _bot()
    interaction, channel = _closing(bot, name="support-mo", can_manage_roles=False)

    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=True):
        await TicketControlView(bot=bot).close.callback(interaction)

    channel.edit.assert_awaited_once_with(name="closed-support-mo", reason="GuildDesk ticket closed")
    assert interaction.response.send_message.call_args.kwargs["embed"].title == "Ticket closed"
    assert "Manage Roles permission (optional)" in interaction.followup.send.call_args.args[0]


async def test_close_also_locks_members_out_when_the_bot_may_manage_roles() -> None:
    bot = _bot()
    me, opener, staff_role = MagicMock(spec=discord.Member), MagicMock(spec=discord.Member), MagicMock(spec=discord.Role)
    rules = {opener: discord.PermissionOverwrite(view_channel=True, send_messages=True),
             staff_role: discord.PermissionOverwrite(view_channel=True, send_messages=True),
             me: discord.PermissionOverwrite(send_messages=True)}
    interaction, channel = _closing(bot, name="support-mo", can_manage_roles=True, overwrites=rules)
    channel.guild.me = me

    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=True):
        await TicketControlView(bot=bot).close.callback(interaction)

    locked = channel.edit.call_args_list[-1].kwargs["overwrites"]
    assert locked[opener].send_messages is False and locked[opener].view_channel is True
    assert locked[staff_role].send_messages is True and locked[me].send_messages is True
    interaction.followup.send.assert_not_awaited()


async def test_close_still_reports_success_when_discord_refuses_the_rename() -> None:
    bot = _bot()
    interaction, _channel = _closing(bot, name="support-mo", can_manage_roles=False, rename_fails=True)

    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=True):
        await TicketControlView(bot=bot).close.callback(interaction)

    assert interaction.response.send_message.call_args.kwargs["embed"].title == "Ticket closed"
    assert "couldn't rename" in interaction.followup.send.call_args.args[0]


async def test_reopening_a_closed_ticket_renames_its_channel_back_and_unlocks_it() -> None:
    bot = _bot()
    bot.api_client.reopen_ticket = AsyncMock(return_value=TicketResult(ok=True, ticket=_ticket(status="open")))
    me, opener, staff_role = MagicMock(spec=discord.Member), MagicMock(spec=discord.Member), MagicMock(spec=discord.Role)
    rules = {opener: discord.PermissionOverwrite(view_channel=True, send_messages=False, attach_files=False,
                                                 add_reactions=False),
             staff_role: discord.PermissionOverwrite(view_channel=True, send_messages=True),
             me: discord.PermissionOverwrite(send_messages=True)}
    interaction, channel = _closing(bot, name="closed-support-mo", can_manage_roles=True, overwrites=rules)
    bot.api_client.get_ticket_by_channel.return_value = TicketResult(ok=True, ticket=_ticket(status="closed"))
    channel.guild.me = me
    channel.id = 222

    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=True):
        await TicketControlView(bot=bot).reopen.callback(interaction)

    bot.api_client.reopen_ticket.assert_awaited_once_with(ticket_id="ticket-1")
    assert channel.edit.call_args_list[0].kwargs == {"name": "support-mo", "reason": "GuildDesk ticket reopened"}
    unlocked = channel.edit.call_args_list[-1].kwargs["overwrites"]
    assert unlocked[opener].send_messages is True and unlocked[opener].attach_files is True
    assert unlocked[opener].add_reactions is None and unlocked[opener].view_channel is True
    bot.ticket_sync.forget_closed_notice.assert_called_once_with(222)
    interaction.followup.send.assert_not_awaited()


async def test_reopening_a_resolved_ticket_leaves_its_channel_alone() -> None:
    bot = _bot()
    bot.api_client.reopen_ticket = AsyncMock(return_value=TicketResult(ok=True, ticket=_ticket(status="claimed")))
    interaction, channel = _closing(bot, name="support-mo", can_manage_roles=True)
    bot.api_client.get_ticket_by_channel.return_value = TicketResult(ok=True, ticket=_ticket(status="resolved"))

    with patch("discord_bot.views.ticket_views.has_staff_role_permission", return_value=True):
        await TicketControlView(bot=bot).reopen.callback(interaction)

    channel.edit.assert_not_awaited()
