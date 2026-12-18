from __future__ import annotations

import httpx

from discord_bot.services.api_client import ApiClient, OnNowEntry


def _client(handler, *, bot_service_secret: str = "the-secret") -> ApiClient:
    return ApiClient(
        base_url="http://backend.test", bot_service_secret=bot_service_secret,
        transport=httpx.MockTransport(handler),
    )


async def test_list_ticket_categories_returns_parsed_categories() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/guilds/111/ticket-categories"
        return httpx.Response(
            200,
            json={"data": [{"id": "1", "name": "Billing", "discord_category_channel_id": "222", "staff_discord_role_ids": ["role-1"]}]},
        )

    result = await _client(handler).list_ticket_categories(discord_guild_id="111")

    assert result.ok is True
    assert len(result.categories) == 1
    assert result.categories[0].name == "Billing"


async def test_list_ticket_categories_handles_error_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"code": "unauthorized", "message": "Missing or invalid bot service secret"})

    result = await _client(handler).list_ticket_categories(discord_guild_id="111")

    assert result.ok is False
    assert result.categories == []


async def test_create_ticket_category_returns_the_created_category() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/guilds/111/ticket-categories"
        assert request.headers["X-GuildDesk-Bot-Secret"] == "the-secret"
        return httpx.Response(
            201, json={"data": {"id": "1", "name": "Billing", "discord_category_channel_id": "222", "staff_discord_role_ids": []}}
        )

    result = await _client(handler).create_ticket_category(
        discord_guild_id="111", name="Billing", discord_category_channel_id="222", staff_discord_role_ids=[],
    )

    assert result.ok is True
    assert result.category.name == "Billing"


async def test_create_ticket_returns_the_created_ticket() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/tickets"
        assert __import__("json").loads(request.content)["category_id"] == "category-1"
        return httpx.Response(
            201,
            json={"data": {"id": "1", "category_id": "category-1", "ticket_number": 1, "discord_channel_id": "222", "title": "Help", "status": "open", "claimed_by_discord_user_id": None}},
        )

    result = await _client(handler).create_ticket(
        discord_guild_id="111", discord_channel_id="222", category_id="category-1",
        title="Help", opener_discord_user_id="333",
    )

    assert result.ok is True
    assert result.ticket.status == "open"
    assert result.ticket.category_id == "category-1"


async def test_create_ticket_surfaces_backend_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"code": "guild_not_linked_for_tickets", "message": "Discord guild '111' is not linked to a GuildDesk organization"})

    result = await _client(handler).create_ticket(
        discord_guild_id="111", discord_channel_id="222", category_id="category-1",
        title="Help", opener_discord_user_id="333",
    )

    assert result.ok is False
    assert "not linked" in result.error_message


async def test_get_ticket_by_channel_returns_the_ticket() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/tickets/by-channel/222"
        return httpx.Response(
            200,
            json={"data": {"id": "1", "ticket_number": 1, "discord_channel_id": "222", "title": "Help", "status": "claimed", "claimed_by_discord_user_id": "777"}},
        )

    result = await _client(handler).get_ticket_by_channel(discord_channel_id="222")

    assert result.ok is True
    assert result.ticket.claimed_by_discord_user_id == "777"


async def test_claim_ticket_returns_ok_on_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/tickets/1/claim"
        return httpx.Response(
            200,
            json={"data": {"id": "1", "ticket_number": 1, "discord_channel_id": "222", "title": "Help", "status": "claimed", "claimed_by_discord_user_id": "777"}},
        )

    result = await _client(handler).claim_ticket(ticket_id="1", claimant_discord_user_id="777")

    assert result.ok is True
    assert result.ticket.status == "claimed"


async def test_unclaim_ticket_returns_ok_on_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/tickets/1/unclaim"
        return httpx.Response(
            200,
            json={"data": {"id": "1", "ticket_number": 1, "discord_channel_id": "222", "title": "Help", "status": "open", "claimed_by_discord_user_id": None}},
        )

    result = await _client(handler).unclaim_ticket(ticket_id="1")

    assert result.ok is True
    assert result.ticket.status == "open"


async def test_transfer_ticket_returns_ok_on_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/tickets/1/transfer"
        return httpx.Response(
            200,
            json={"data": {"id": "1", "ticket_number": 1, "discord_channel_id": "222", "title": "Help", "status": "claimed", "claimed_by_discord_user_id": "888"}},
        )

    result = await _client(handler).transfer_ticket(ticket_id="1", new_claimant_discord_user_id="888")

    assert result.ok is True
    assert result.ticket.claimed_by_discord_user_id == "888"


async def test_close_ticket_returns_ok_on_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/tickets/1/close"
        return httpx.Response(
            200,
            json={"data": {"id": "1", "ticket_number": 1, "discord_channel_id": "222", "title": "Help", "status": "closed", "claimed_by_discord_user_id": None}},
        )

    result = await _client(handler).close_ticket(ticket_id="1", closed_by_discord_user_id="999")

    assert result.ok is True
    assert result.ticket.status == "closed"


async def test_ticket_methods_handle_transport_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    result = await _client(handler).unclaim_ticket(ticket_id="1")

    assert result.ok is False
    assert result.error_message == "Could not reach the GuildDesk API"


async def test_add_ticket_message_by_channel_sends_idempotency_fields() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/tickets/by-channel/222/messages"
        payload = __import__("json").loads(request.content)
        assert payload == {
            "body": "Hello",
            "author_discord_user_id": "333",
            "discord_message_id": "444",
        }
        return httpx.Response(201, json={"data": {"id": "message"}})

    result = await _client(handler).add_ticket_message_by_channel(
        discord_channel_id="222",
        body="Hello",
        author_discord_user_id="333",
        discord_message_id="444",
    )

    assert result.ok is True


async def test_non_ticket_channel_is_identified_without_raising() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={"code": "not_found", "message": "Ticket was not found"},
        )

    result = await _client(handler).add_ticket_message_by_channel(
        discord_channel_id="ordinary-channel",
        body="Hello",
        author_discord_user_id="333",
        discord_message_id="444",
    )

    assert result.ok is False
    assert result.not_a_ticket_channel is True


async def test_upload_ticket_attachment_uses_multipart_and_bot_secret() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/tickets/by-channel/222/attachments"
        assert request.headers["X-GuildDesk-Bot-Secret"] == "the-secret"
        assert b'filename="proof.txt"' in request.content
        assert b"attachment-1" in request.content
        assert b"proof" in request.content
        return httpx.Response(201, json={"data": {"id": "attachment"}})

    result = await _client(handler).upload_ticket_attachment_by_channel(
        discord_channel_id="222",
        filename="proof.txt",
        content_type="text/plain",
        content=b"proof",
        uploaded_by_discord_user_id="333",
        discord_attachment_id="attachment-1",
    )

    assert result.ok is True


async def test_staff_on_now_calls_the_bot_endpoint_with_the_secret() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/staff/on-now"
        assert request.url.params["discord_guild_id"] == "111"
        assert request.url.params["tz"] == "Africa/Cairo"
        assert request.headers["X-GuildDesk-Bot-Secret"] == "the-secret"
        return httpx.Response(200, json={"data": [{"display_name": "Mo", "start_time": "09:00", "end_time": "17:00"}]})

    result = await _client(handler).staff_on_now(discord_guild_id="111", tz="Africa/Cairo")
    assert result.ok and result.entries == [OnNowEntry("Mo", "09:00", "17:00")]

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"code": "x", "message": "Discord guild '111' is not linked"})

    result = await _client(failing).staff_on_now(discord_guild_id="111")
    assert not result.ok and "not linked" in result.error_message


async def test_active_tickets_are_fetched_page_by_page_until_a_short_page() -> None:
    from discord_bot.services import api_client as module

    ids = [f"00000000-0000-7000-8000-{i:012d}" for i in range(450)]
    seen_params = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/guilds/111/active-tickets"
        params = dict(request.url.params)
        seen_params.append(params)
        start = ids.index(params["after_ticket_id"]) + 1 if "after_ticket_id" in params else 0
        page = ids[start:start + int(params["limit"])]
        return httpx.Response(200, json={"data": [
            {"ticket_id": t, "discord_channel_id": str(i), "last_discord_message_id": None}
            for i, t in enumerate(page, start)]})

    result = await _client(handler).list_active_tickets_for_sync(discord_guild_id="111")

    assert result.ok and [t.ticket_id for t in result.tickets] == ids
    assert len(seen_params) == 3 and all(p["limit"] == str(module.ACTIVE_TICKETS_PAGE_SIZE) for p in seen_params)
    assert "after_ticket_id" not in seen_params[0] and seen_params[1]["after_ticket_id"] == ids[199]


async def test_a_failing_page_fails_the_whole_checkpoint() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(200, json={"data": [
                {"ticket_id": f"t{i}", "discord_channel_id": str(i), "last_discord_message_id": None}
                for i in range(200)]})
        return httpx.Response(503, json={"message": "down"})

    result = await _client(handler).list_active_tickets_for_sync(discord_guild_id="111")
    assert not result.ok and result.tickets == []


async def test_archived_ids_asks_about_one_page() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/discord/tickets/by-channel/222/archived"
        body = __import__("json").loads(request.content)
        assert body == {"message_ids": ["1", "2"], "attachment_ids": ["9"]}
        return httpx.Response(200, json={"data": {"message_ids": ["2"], "attachment_ids": []}})

    result = await _client(handler).archived_ids(discord_channel_id="222", message_ids=["1", "2"],
                                                 attachment_ids=["9"])
    assert result.ok and result.message_ids == {"2"} and result.attachment_ids == frozenset()


async def test_remember_member_names_puts_the_names() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT" and request.url.path == "/api/v1/discord/guilds/111/member-names"
        assert __import__("json").loads(request.content) == {"names": {"5": "Mo"}}
        return httpx.Response(200, json={"data": {"stored": 1}})

    assert await _client(handler).remember_member_names(discord_guild_id="111", names={"5": "Mo"}) is True
    assert await _client(lambda r: httpx.Response(422, json={})).remember_member_names(
        discord_guild_id="111", names={"5": "Mo"}) is False


async def test_resolve_and_reopen_call_the_bot_endpoints() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.content))
        return httpx.Response(200, json={"data": {
            "id": "t1", "org_id": "o", "discord_guild_id": "g", "ticket_number": 1, "discord_channel_id": "c",
            "title": "x", "status": "resolved", "category_id": None, "opener_discord_user_id": "1",
            "claimed_by_discord_user_id": None, "created_at": "2026-12-13T00:00:00Z"}})

    client = _client(handler)
    assert (await client.resolve_ticket(ticket_id="t1", resolved_by_discord_user_id="9")).ok
    assert (await client.reopen_ticket(ticket_id="t1")).ok
    assert seen[0][0] == "/api/v1/discord/tickets/t1/resolve" and b'"resolved_by_discord_user_id"' in seen[0][1]
    assert seen[1][0] == "/api/v1/discord/tickets/t1/reopen"


async def test_link_member_account_posts_the_code() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.content))
        return httpx.Response(200, json={"data": {"user_id": "u", "discord_user_id": "9", "linked_at": "x"}})

    assert (await _client(handler).link_member_account(code="C0DE", discord_guild_id="1", discord_user_id="9")).ok
    assert seen[0][0] == "/api/v1/discord/member-links" and b'"code":"C0DE"' in seen[0][1].replace(b" ", b"")
