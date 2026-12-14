from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands, tasks

MENTION_PATTERN = re.compile(r"<@!?(\d+)>")
CHANNEL_MENTION_PATTERN = re.compile(r"<#(\d+)>")
MAX_ROSTER_SIZE = 5
TEAMMATE_COUNT = 4
GROUP_SIZE = 12
MAX_GROUPS_PER_LOBBY = 3
TIME_PATTERN = re.compile(r"^(?:0?[1-9]|1[0-2]):[0-5]\d\s?(?:AM|PM)$", re.IGNORECASE)
STORE_PATH = Path(__file__).resolve().parents[2] / "data" / "scrims.json"
SUPPORT_SERVER_URL = "https://discord.gg/trAjccpNq3"
INDIA_TIMEZONE = ZoneInfo("Asia/Kolkata")
GROUP_BUTTON_EMOJI = "📖"
logger = logging.getLogger(__name__)


class ScrimStorageError(RuntimeError):
    pass


async def _delete_message_after_delay(message: discord.Message) -> None:
    await asyncio.sleep(5)
    try:
        await message.delete()
    except discord.NotFound:
        pass
    except (discord.Forbidden, discord.HTTPException):
        logger.warning("Could not delete temporary scrim message %s.", message.id)


def _schedule_message_deletion(message: discord.Message) -> None:
    asyncio.create_task(_delete_message_after_delay(message))


async def _send_temporary_interaction_message(
    interaction: discord.Interaction,
    content: str | None = None,
    *,
    embed: discord.Embed | None = None,
    allowed_mentions: discord.AllowedMentions | None = None,
) -> None:
    if interaction.response.is_done():
        message = await interaction.followup.send(
            content,
            embed=embed,
            allowed_mentions=allowed_mentions,
            ephemeral=True,
            wait=True,
        )
    else:
        await interaction.response.send_message(
            content,
            embed=embed,
            allowed_mentions=allowed_mentions,
            ephemeral=True,
        )
        message = await interaction.original_response()
    _schedule_message_deletion(message)


def has_scrims_permission(member: discord.Member) -> bool:
    permissions = member.guild_permissions
    return permissions.administrator or permissions.manage_guild


def get_scrim_groups(scrim: dict[str, Any]) -> list[dict[str, Any]]:
    groups = scrim.get("groups")
    if isinstance(groups, list):
        return [group for group in groups if isinstance(group, dict)]
    if all(
        scrim.get(key) is not None
        for key in ("group_number", "group_time", "group_matches")
    ):
        return [
            {
                "group_number": scrim["group_number"],
                "time": scrim["group_time"],
                "slots": scrim.get("group_slots", scrim.get("slots", "Not set")),
                "matches": scrim["group_matches"],
            }
        ]
    return []


def make_scrim_embed(
    scrim: dict[str, Any],
) -> discord.Embed:
    lobby_number = scrim.get("lobby_number", 1)
    status = "Open" if scrim.get("is_open", False) else "Close"
    embed = discord.Embed(
        title=f"Lobby {lobby_number}",
        description=(
            "# Registration\n\n"
            "Choose a lobby to register your team.\n\n"
            "Select the lobby you want to register for using the buttons below."
        ),
        color=discord.Color.green() if status == "Open" else discord.Color.red(),
    )
    groups = get_scrim_groups(scrim)
    if groups:
        for group in groups[:MAX_GROUPS_PER_LOBBY]:
            group_team_count = sum(
                team.get("group_number", 1) == group["group_number"]
                for team in scrim.get("teams", [])
            )
            group_status = (
                "Open"
                if scrim.get("is_open", False)
                and group_team_count < min(group["slots"], 12)
                else "Close"
            )
            embed.add_field(
                name=f"🎮 Group {group['group_number']}",
                value=(
                    f"Time: {group['time']}\n"
                    f"Status: {group_status}\n"
                    f"Slots: {group['slots']}\n"
                    f"Matches: {group['matches']}"
                ),
                inline=False,
            )
    else:
        embed.add_field(
            name="🎮 Group",
            value=(
                f"Time: Not set\nStatus: {status}\n"
                f"Slots: {scrim.get('slots', 'Not set')}\nMatches: Not set"
            ),
            inline=False,
        )
    embed.set_footer(text="Made by LIVYYYY and Lord Development")
    return embed


def is_registration_window_open(
    scrim: dict[str, Any],
    *,
    now: datetime | None = None,
) -> bool:
    open_value = scrim.get("open_time")
    close_value = scrim.get("auto_reg_off_time")
    if not isinstance(open_value, str) or not isinstance(close_value, str):
        return True

    normalized_open = normalize_scrim_time(open_value)
    normalized_close = normalize_scrim_time(close_value)
    if normalized_open is None or normalized_close is None:
        return False
    try:
        open_time = datetime.strptime(normalized_open, "%I:%M %p").time()
        close_time = datetime.strptime(normalized_close, "%I:%M %p").time()
    except ValueError:
        return False

    current_time = (now or datetime.now(INDIA_TIMEZONE)).astimezone(INDIA_TIMEZONE).time()
    if open_time <= close_time:
        return open_time <= current_time < close_time
    return current_time >= open_time or current_time < close_time


def normalize_scrim_time(value: str) -> str | None:
    normalized = value.strip().upper()
    if not TIME_PATTERN.fullmatch(normalized):
        return None
    return re.sub(r"\s*(AM|PM)$", r" \1", normalized)


def group_role_removal_date(
    group_time: str,
    *,
    now: datetime | None = None,
) -> str | None:
    normalized_time = normalize_scrim_time(group_time)
    if normalized_time is None:
        return None
    try:
        parsed_time = datetime.strptime(normalized_time, "%I:%M %p").time()
    except ValueError:
        return None

    current = (now or datetime.now(INDIA_TIMEZONE)).astimezone(INDIA_TIMEZONE)
    for scheduled_date in (current.date(), current.date() - timedelta(days=1)):
        scheduled_at = datetime.combine(
            scheduled_date,
            parsed_time,
            tzinfo=INDIA_TIMEZONE,
        )
        removal_at = scheduled_at + timedelta(hours=1)
        if removal_at <= current and removal_at.date() == current.date():
            return scheduled_date.isoformat()
    return None


def make_scrims_manager_embed(scrim: dict[str, Any] | None) -> discord.Embed:
    embed = discord.Embed(
        title="Domestic Smart scrim manager",
        color=discord.Color.blurple(),
    )
    if scrim is None:
        embed.description = "No scrim is set up yet."
        return embed

    lobbies = [scrim]
    additional = scrim.get("additional_lobbies", {})
    if isinstance(additional, dict):
        lobbies.extend(lobby for lobby in additional.values() if isinstance(lobby, dict))
    embed.description = "\n".join(
        f"{index:02}: <#{lobby['registration_channel_id']}> "
        f"(`{lobby['registration_channel_id']}`) - Lobby {lobby.get('lobby_number', 1)}"
        if isinstance(lobby.get("registration_channel_id"), int)
        else f"{index:02}: Lobby {lobby.get('lobby_number', 1)} — Registration channel not set"
        for index, lobby in enumerate(
            sorted(lobbies, key=lambda entry: entry.get("lobby_number", 1)),
            start=1,
        )
    )
    return embed


def make_slotlist_embeds(scrim: dict[str, Any]) -> list[tuple[int, discord.Embed]]:
    groups = get_scrim_groups(scrim) or [
        {"group_number": 1, "slots": scrim.get("slots", 12)}
    ]
    result: list[tuple[int, discord.Embed]] = []
    for group in groups[:MAX_GROUPS_PER_LOBBY]:
        group_number = int(group["group_number"])
        teams = [
            team
            for team in scrim.get("teams", [])
            if team.get("group_number", 1) == group_number
        ][:12]
        lines = [
            f"Slot {slot_number} - "
            f"{discord.utils.escape_markdown(team['team_name'])}"
            for slot_number, team in enumerate(teams, start=1)
        ] or ["No teams registered yet."]
        description = "\n\n".join(lines)
        embed = discord.Embed(
            title=f"{scrim.get('name', 'Scrim')} - Group {group_number}",
            description=description[:4000],
            color=discord.Color.yellow(),
        )
        embed.set_footer(text="Made by LIVYYYY")
        result.append((group_number, embed))
    return result


def make_setup_embed(scrim: dict[str, Any]) -> discord.Embed:
    role_id = scrim.get("assigned_role_id")
    embed = discord.Embed(title="Scrim Setup", color=discord.Color.blurple())
    embed.add_field(
        name="1️⃣ Assigned role",
        value=f"<@&{role_id}> (`{role_id}`)" if role_id else "Not set",
        inline=False,
    )
    embed.add_field(
        name="2️⃣ Slots",
        value=str(scrim["slots"]) if "slots" in scrim.get("configured", []) else "Not set",
        inline=False,
    )
    embed.add_field(
        name="3️⃣ Scrim Name",
        value=scrim["name"] if "name" in scrim.get("configured", []) else "Not set",
        inline=False,
    )
    embed.add_field(
        name="4️⃣ Open Time",
        value=scrim.get("open_time", "Not set"),
        inline=False,
    )
    embed.add_field(
        name="5️⃣ Auto Reg-Off Time",
        value=scrim.get("auto_reg_off_time", "Not set"),
        inline=False,
    )
    embed.add_field(
        name="Set Lobby",
        value=str(scrim["lobby_number"]) if scrim.get("lobby_number") else "Not set",
        inline=False,
    )
    for field_name, key in (
        ("Set Channel", "registration_channel_id"),
        ("Set Slotlist Channel", "slotlist_channel_id"),
    ):
        channel_id = scrim.get(key)
        embed.add_field(
            name=field_name,
            value=f"<#{channel_id}> (`{channel_id}`)" if channel_id else "Not set",
            inline=False,
        )
    groups = get_scrim_groups(scrim)
    group_summary = "\n".join(
        f"Group {group['group_number']}: {group['time']} | "
        f"Slots: {group['slots']} | Matches: {group['matches']}"
        for group in groups
    ) or "Not set"
    embed.add_field(name="Set Group", value=group_summary, inline=False)
    return embed


def make_group_embeds(teams: list[dict[str, Any]]) -> list[discord.Embed]:
    embeds: list[discord.Embed] = []
    for start in range(0, len(teams), GROUP_SIZE):
        group_teams = teams[start : start + GROUP_SIZE]
        group_number = start // GROUP_SIZE + 1
        description = "\n".join(
            f"Slot {slot_number} - {discord.utils.escape_markdown(team['team_name'])}"
            for slot_number, team in enumerate(
                group_teams,
                start=start + 1,
            )
        )
        embeds.append(
            discord.Embed(
                title=f"Group {group_number}",
                description=description,
                color=discord.Color.yellow(),
            )
        )
    return embeds


def make_slot_manager_embed(registration_channel_id: int | None) -> discord.Embed:
    registration_channel = (
        f"<#{registration_channel_id}> (`{registration_channel_id}`)"
        if registration_channel_id is not None
        else "Not configured"
    )
    embed = discord.Embed(
        description=(
            f"Registration Channel: {registration_channel}\n\n"
            "⋯ Click Cancel My Slot below to cancel your slot.\n"
            "⋯ Click Change Team Name if you want to update your team name.\n"
            "⋯ Click My Slot to get info about all your slots."
        ),
        color=discord.Color.blurple(),
    )
    embed.set_author(name="Scrims Slot Manager -", url="https://discord.gg/trAjccpNq3")
    embed.set_footer(text="Made By Livyyyy")
    return embed
    
def make_no_slot_embed(registration_channel_id: int | None) -> discord.Embed:
    channel_text = (
        f"<#{registration_channel_id}> (`{registration_channel_id}`)"
        if registration_channel_id is not None
        else "the registration channel"
    )
    embed = discord.Embed(
        description=(
            "You don't have any slot, because you haven't registered in "
            f"{channel_text}."
        ),
        color=discord.Color.red(),
    )
    embed.set_author(name="Scrims Slot Manager", url=SUPPORT_SERVER_URL)
    return embed


def parse_registration_format(value: str) -> tuple[str, list[int]] | None:
    mentioned_ids = [int(member_id) for member_id in MENTION_PATTERN.findall(value)]
    if len(mentioned_ids) != TEAMMATE_COUNT or len(set(mentioned_ids)) != TEAMMATE_COUNT:
        return None

    lines = [line.strip() for line in value.splitlines() if line.strip()]
    if not lines:
        return None
    team_name = MENTION_PATTERN.sub("", lines[0]).strip(" \t,;:-")
    if not team_name:
        team_name = next(
            (
                line.strip(" \t,;:-")
                for line in lines[1:]
                if not MENTION_PATTERN.search(line)
            ),
            "",
        )
    if not team_name or len(team_name) > 80:
        return None
    return team_name, mentioned_ids


class TeamRegistrationModal(discord.ui.Modal, title="Enter Your Format"):
    registration_format = discord.ui.TextInput(
        label="Enter Your Format",
        placeholder=(
            "Enter your format like this:\n"
            "Team Name\n"
            "@gtdoom\n@gthy\n@cp\n@python"
        ),
        style=discord.TextStyle.paragraph,
        max_length=1000,
    )

    def __init__(
        self,
        cog: Scrims,
        guild: discord.Guild,
        user_id: int,
        lobby_number: int,
        group_number: int,
    ):
        super().__init__(timeout=120)
        self.cog = cog
        self.guild = guild
        self.user_id = user_id
        self.lobby_number = lobby_number
        self.group_number = group_number

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild.id
            or interaction.user.id != self.user_id
            or not isinstance(interaction.user, discord.Member)
        ):
            await _send_temporary_interaction_message(interaction, "Use this form in the server.")
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        parsed_format = parse_registration_format(self.registration_format.value)
        if parsed_format is None:
            await _send_temporary_interaction_message(
                interaction,
                "please use valid tags.",
            )
            return
        name, mentioned_ids = parsed_format

        if self.cog.find_member_team(
            self.guild.id,
            interaction.user.id,
            lobby_number=self.lobby_number,
            group_number=self.group_number,
        ) is not None:
            await _send_temporary_interaction_message(
                interaction,
                "You're already registered for this scrim.",
            )
            return

        if self.cog.is_registration_banned(self.guild.id, interaction.user.id):
            await _send_temporary_interaction_message(
                interaction,
                "You are currently banned from scrim registration.",
            )
            return

        channel_id = self.cog.get_registration_channel_id(
            self.guild.id,
            self.lobby_number,
        )
        channel = self.guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            await _send_temporary_interaction_message(
                interaction,
                "The registration channel is missing. Ask a server manager to run `/scrims setup` again.",
            )
            return

        member_ids = [interaction.user.id]
        for member_id in mentioned_ids:
            member = self.guild.get_member(member_id)
            if member is None:
                try:
                    member = await self.guild.fetch_member(member_id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    member = None
            if member is None:
                await _send_temporary_interaction_message(
                    interaction,
                    "please use valid tags.",
                )
                return
            if member_id != interaction.user.id:
                member_ids.append(member_id)

        duplicate = next(
            (
                (member_id, team_name)
                for member_id in member_ids
                if (
                    team_name := self.cog.find_member_team(
                        self.guild.id,
                        member_id,
                        lobby_number=self.lobby_number,
                        group_number=self.group_number,
                    )
                ) is not None
            ),
            None,
        )
        if duplicate is not None:
            duplicate_member_id, existing_team_name = duplicate
            existing_member = self.guild.get_member(duplicate_member_id)
            if existing_member is not None:
                duplicate_embed = discord.Embed(
                    description=f"{existing_member.mention} this user was in team **{discord.utils.escape_markdown(existing_team_name)}**.",
                    color=discord.Color.red(),
                )
                duplicate_message = await channel.send(
                    embed=duplicate_embed,
                    allowed_mentions=discord.AllowedMentions(users=[existing_member]),
                )
                _schedule_message_deletion(duplicate_message)
            await _send_temporary_interaction_message(
                interaction,
                "Registration cancelled: a teammate is already registered.",
            )
            return

        try:
            team_id = self.cog.reserve_team(
                self.guild.id,
                interaction.user.id,
                name,
                member_ids,
                "",
                "",
                lobby_number=self.lobby_number,
                group_number=self.group_number,
            )
        except ValueError as error:
            await _send_temporary_interaction_message(interaction, str(error))
            return
        except ScrimStorageError:
            await _send_temporary_interaction_message(
                interaction,
                "I couldn't save this registration locally. Please try again later.",
            )
            return

        scrim = self.cog.get_lobby(self.guild.id, self.lobby_number)
        if scrim is None:
            await _send_temporary_interaction_message(
                interaction,
                "This scrim lobby is no longer available.",
            )
            return
        role_id = scrim.get("assigned_role_id")
        role = self.guild.get_role(role_id) if role_id else None
        try:
            if role is None:
                raise ValueError("The assigned scrim role no longer exists.")
            await interaction.user.add_roles(role, reason=f"Registered for {scrim['name']}")
        except (discord.Forbidden, discord.HTTPException, ValueError):
            try:
                self.cog.delete_team(team_id)
            except ScrimStorageError:
                logger.exception(
                    "Could not roll back scrim registration %s after role assignment failed.",
                    team_id,
                )
                await _send_temporary_interaction_message(
                    interaction,
                    "I couldn't assign the scrim role, and couldn't safely roll back the registration. "
                    "Please contact a server administrator before trying again.",
                )
                return
            await _send_temporary_interaction_message(
                interaction,
                "I couldn't assign the scrim role. Check my role position and permissions, then try again.",
            )
            return

        scrim = self.cog.get_lobby(self.guild.id, self.lobby_number)
        if scrim is None:
            await _send_temporary_interaction_message(
                interaction,
                "This scrim lobby is no longer available.",
            )
            return
        try:
            await self.cog.refresh_slotlist_embed(
                self.guild,
                lobby_number=self.lobby_number,
            )
        except (ScrimStorageError, discord.Forbidden, discord.HTTPException, LookupError):
            logger.exception(
                "Scrim team %s was registered but its slot list could not be refreshed.",
                team_id,
            )
            await self.cog.refresh_registration_embed(
                self.guild,
                lobby_number=self.lobby_number,
            )
            await _send_temporary_interaction_message(
                interaction,
                f"Team **{name}** is registered, but I couldn't update the slot list. Please alert a server manager.",
            )
            return

        await self.cog.refresh_registration_embed(
            self.guild,
            lobby_number=self.lobby_number,
        )
        scrim = self.cog.get_lobby(self.guild.id, self.lobby_number)
        if scrim is None:
            return
        slots_full = self.cog.are_all_group_slots_full(
            self.guild.id,
            self.lobby_number,
        )
        if slots_full:
            try:
                await channel.send(
                    f"🏁 {scrim['name']} slots are full. Registrations are now closed."
                )
            except (discord.Forbidden, discord.HTTPException):
                logger.warning(
                    "Registration succeeded for team %s, but the full-slots announcement failed.",
                    team_id,
                    exc_info=True,
                )
        await _send_temporary_interaction_message(interaction, f"Team **{name}** registered.")

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
    ) -> None:
        logger.error(
            "Scrim registration form failed for user %s in guild %s.",
            interaction.user.id,
            interaction.guild_id,
            exc_info=(type(error), error, error.__traceback__),
        )
        await _send_temporary_interaction_message(
            interaction,
            "An error occurred while processing your registration. Check the slot list before submitting again.",
        )

    async def on_timeout(self) -> None:
        channel_id = self.cog.get_registration_channel_id(
            self.guild.id,
            self.lobby_number,
        )
        channel = self.guild.get_channel(channel_id) if channel_id else None
        if isinstance(channel, discord.TextChannel):
            timeout_message = await channel.send(
                f"<@{self.user_id}> Times Up.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            _schedule_message_deletion(timeout_message)


class PunishModal(discord.ui.Modal, title="Punish Scrim Member"):
    days_input = discord.ui.TextInput(
        label="Days",
        placeholder="Enter the number of days",
        max_length=4,
    )
    reason_input = discord.ui.TextInput(
        label="Reason",
        placeholder="Enter the reason",
        style=discord.TextStyle.paragraph,
        max_length=500,
    )

    def __init__(
        self,
        cog: Scrims,
        guild: discord.Guild,
        lobby_number: int,
        group_number: int,
        channel: discord.TextChannel,
    ):
        super().__init__(timeout=180)
        self.cog = cog
        self.guild = guild
        self.lobby_number = lobby_number
        self.group_number = group_number
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild.id
            or not isinstance(interaction.user, discord.Member)
            or not self.cog.has_idp_admin_role(
                self.guild.id,
                self.lobby_number,
                interaction.user,
            )
        ):
            await interaction.response.send_message(
                "Only members with the idp-admin role can use Punish.",
                ephemeral=True,
            )
            return

        days_value = self.days_input.value.strip()
        reason = self.reason_input.value.strip()
        if not days_value.isdecimal() or not 1 <= int(days_value) <= 3650:
            await interaction.response.send_message(
                "Days must be a number from 1 to 3650.",
                ephemeral=True,
            )
            return
        if not reason:
            await interaction.response.send_message(
                "Enter a reason for the punishment.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            "Mention the server member to ban from scrim registration. This request expires in 2 minutes.",
            ephemeral=True,
        )
        try:
            target_message = await self.cog.bot.wait_for(
                "message",
                timeout=120,
                check=lambda message: (
                    message.author.id == interaction.user.id
                    and message.channel.id == self.channel.id
                    and message.guild is not None
                    and message.guild.id == self.guild.id
                ),
            )
        except TimeoutError:
            await interaction.followup.send(
                "Punishment request expired.",
                ephemeral=True,
            )
            return

        mentioned_ids = MENTION_PATTERN.findall(target_message.content)
        if len(mentioned_ids) != 1:
            await interaction.followup.send(
                "Please mention exactly one server member.",
                ephemeral=True,
            )
            return
        target_id = int(mentioned_ids[0])
        target = self.guild.get_member(target_id)
        if target is None:
            try:
                target = await self.guild.fetch_member(target_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                target = None
        if target is None:
            await interaction.followup.send(
                "Please mention a valid member of this server.",
                ephemeral=True,
            )
            return

        try:
            await self.cog.add_registration_ban(
                self.guild,
                target,
                days=int(days_value),
                reason=reason,
                moderator=interaction.user,
                lobby_number=self.lobby_number,
                group_number=self.group_number,
            )
        except (ScrimStorageError, discord.Forbidden, discord.HTTPException, LookupError):
            logger.exception("Could not complete scrim punishment for user %s.", target.id)
            await interaction.followup.send(
                "I couldn't complete or log this punishment. Check my permissions and try again.",
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            f"{target.mention} is banned from scrim registration for {days_value} day(s).",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


class PunishButton(discord.ui.Button):
    def __init__(
        self,
        cog: Scrims,
        guild_id: int,
        lobby_number: int,
        group_number: int,
    ):
        super().__init__(
            label="Punish",
            style=discord.ButtonStyle.danger,
            custom_id=f"scrims:punish:{guild_id}:{lobby_number}:{group_number}",
        )
        self.cog = cog
        self.guild_id = guild_id
        self.lobby_number = lobby_number
        self.group_number = group_number

    async def callback(self, interaction: discord.Interaction) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or not isinstance(interaction.user, discord.Member)
            or not self.cog.has_idp_admin_role(
                self.guild_id,
                self.lobby_number,
                interaction.user,
            )
        ):
            await interaction.response.send_message(
                "Only members with the idp-admin role can use Punish.",
                ephemeral=True,
            )
            return
        if not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message(
                "Punish can only be used in a server text channel.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(
            PunishModal(
                self.cog,
                interaction.guild,
                self.lobby_number,
                self.group_number,
                interaction.channel,
            )
        )


class RefreshButton(discord.ui.Button):
    def __init__(
        self,
        cog: Scrims,
        guild_id: int,
        lobby_number: int,
        group_number: int,
    ):
        super().__init__(
            label="Refresh",
            style=discord.ButtonStyle.secondary,
            custom_id=f"scrims:refresh:{guild_id}:{lobby_number}:{group_number}",
        )
        self.cog = cog
        self.guild_id = guild_id
        self.lobby_number = lobby_number

    async def callback(self, interaction: discord.Interaction) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or not isinstance(interaction.user, discord.Member)
            or not self.cog.has_idp_admin_role(
                self.guild_id,
                self.lobby_number,
                interaction.user,
            )
        ):
            await interaction.response.send_message(
                "you dont have idp admin role",
                ephemeral=True,
            )
            return

        scrim = self.cog.get_lobby(self.guild_id, self.lobby_number)
        if scrim is None:
            await interaction.response.send_message(
                "This scrim lobby is no longer available.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        previous_teams = scrim.get("teams", [])
        scrim["teams"] = []
        try:
            self.cog._save_scrims()
        except ScrimStorageError:
            scrim["teams"] = previous_teams
            logger.exception(
                "Could not clear scrim teams for guild %s lobby %s.",
                self.guild_id,
                self.lobby_number,
            )
            await interaction.followup.send(
                "I couldn't clear the slots because the scrim data could not be saved.",
                ephemeral=True,
            )
            return

        warnings: list[str] = []
        try:
            await self.cog.refresh_slotlist_embed(
                interaction.guild,
                lobby_number=self.lobby_number,
            )
        except (ScrimStorageError, LookupError, discord.Forbidden, discord.HTTPException):
            logger.exception(
                "Could not refresh the slot list after clearing guild %s lobby %s.",
                self.guild_id,
                self.lobby_number,
            )
            warnings.append("I couldn't refresh the slot-list message.")

        if not await self.cog.refresh_registration_embed(
            interaction.guild,
            lobby_number=self.lobby_number,
        ):
            warnings.append("I couldn't refresh the registration message.")

        if warnings:
            await interaction.followup.send(
                "Slots were cleared. " + " ".join(warnings),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            "All slots have been cleared. Teams can register again.",
            ephemeral=True,
        )


class QualifyButton(discord.ui.Button):
    def __init__(
        self,
        cog: Scrims,
        guild_id: int,
        lobby_number: int,
        group_number: int,
    ):
        super().__init__(
            label="QUALIFY TEAM",
            style=discord.ButtonStyle.success,
            custom_id=f"scrims:qualify:{guild_id}:{lobby_number}:{group_number}",
            row=1,
        )
        self.cog = cog
        self.guild_id = guild_id
        self.lobby_number = lobby_number
        self.group_number = group_number

    async def callback(self, interaction: discord.Interaction) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or not isinstance(interaction.user, discord.Member)
            or not self.cog.has_idp_admin_role(
                self.guild_id,
                self.lobby_number,
                interaction.user,
            )
        ):
            await interaction.response.send_message(
                "you dont have idp admin role",
                ephemeral=True,
            )
            return

        scrim = self.cog.get_lobby(self.guild_id, self.lobby_number)
        if scrim is None:
            await interaction.response.send_message(
                "This scrim lobby is no longer available.",
                ephemeral=True,
            )
            return

        teams = [
            team
            for team in scrim.get("teams", [])
            if isinstance(team, dict)
            and team.get("group_number", 1) == self.group_number
            and isinstance(team.get("id"), str)
            and isinstance(team.get("team_name"), str)
            and isinstance(team.get("captain_id"), int)
        ]
        if not teams:
            await interaction.response.send_message(
                "There are no registered teams in this group to qualify.",
                ephemeral=True,
            )
            return

        view = QualifyTeamSelectView(
            self.cog,
            self.guild_id,
            self.lobby_number,
            self.group_number,
            interaction.user.id,
            teams,
        )
        prompt = discord.Embed(
            description="Choose you team you can qualify for next steps ",
            color=discord.Color.blurple(),
        )
        await interaction.response.send_message(
            embed=prompt,
            view=view,
            ephemeral=True,
        )


class QualifyTeamSelect(discord.ui.Select):
    def __init__(
        self,
        cog: Scrims,
        guild_id: int,
        lobby_number: int,
        group_number: int,
        admin_id: int,
        teams: list[dict[str, Any]],
    ):
        self.cog = cog
        self.guild_id = guild_id
        self.lobby_number = lobby_number
        self.group_number = group_number
        self.admin_id = admin_id

        options: list[discord.SelectOption] = []
        for team in teams[:25]:
            captain_id = team["captain_id"]
            captain = cog.bot.get_user(captain_id)
            captain_tag = (
                f"@{captain.name}"
                if captain is not None
                else f"<@{captain_id}>"
            )
            options.append(
                discord.SelectOption(
                    label=team["team_name"][:100],
                    value=team["id"],
                    description=f"Registered by: {captain_tag}"[:100],
                )
            )
        super().__init__(
            placeholder="Choose one or more teams",
            min_values=1,
            max_values=len(options),
            options=options,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or interaction.user.id != self.admin_id
            or not isinstance(interaction.user, discord.Member)
            or not self.cog.has_idp_admin_role(
                self.guild_id,
                self.lobby_number,
                interaction.user,
            )
        ):
            await interaction.response.send_message(
                "you dont have idp admin role",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(
            QualifyTeamModal(
                self.cog,
                self.guild_id,
                self.lobby_number,
                self.group_number,
                self.admin_id,
                list(self.values),
            )
        )


class QualifyTeamSelectView(discord.ui.View):
    def __init__(
        self,
        cog: Scrims,
        guild_id: int,
        lobby_number: int,
        group_number: int,
        admin_id: int,
        teams: list[dict[str, Any]],
    ):
        super().__init__(timeout=180)
        self.add_item(
            QualifyTeamSelect(
                cog,
                guild_id,
                lobby_number,
                group_number,
                admin_id,
                teams,
            )
        )


class QualifyTeamModal(discord.ui.Modal, title="Qualify Selected Teams"):
    position_input = discord.ui.TextInput(
        label="WHICH POST YOU CAN QUALIFYING TEAMS",
        placeholder="T3, T2, T1",
        max_length=100,
    )
    date_input = discord.ui.TextInput(
        label="FILL YOUR DATE",
        placeholder="DD-MM-YYYY",
        max_length=10,
    )

    def __init__(
        self,
        cog: Scrims,
        guild_id: int,
        lobby_number: int,
        group_number: int,
        admin_id: int,
        team_ids: list[str],
    ):
        super().__init__(timeout=180)
        self.cog = cog
        self.guild_id = guild_id
        self.lobby_number = lobby_number
        self.group_number = group_number
        self.admin_id = admin_id
        self.team_ids = team_ids

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or interaction.user.id != self.admin_id
            or not isinstance(interaction.user, discord.Member)
            or not self.cog.has_idp_admin_role(
                self.guild_id,
                self.lobby_number,
                interaction.user,
            )
        ):
            await interaction.response.send_message(
                "you dont have idp admin role",
                ephemeral=True,
            )
            return

        position = self.position_input.value.strip()
        try:
            parsed_date = datetime.strptime(
                self.date_input.value.strip(),
                "%d-%m-%Y",
            )
        except ValueError:
            await interaction.response.send_message(
                "Enter a valid date in DD-MM-YYYY format.",
                ephemeral=True,
            )
            return
        if not position:
            await interaction.response.send_message(
                "Enter the post/level the teams qualify for.",
                ephemeral=True,
            )
            return

        scrim = self.cog.get_lobby(self.guild_id, self.lobby_number)
        selected_teams = [
            team
            for team in scrim.get("teams", [])
            if isinstance(team, dict)
            and team.get("id") in self.team_ids
            and team.get("group_number", 1) == self.group_number
        ] if scrim is not None else []
        if len(selected_teams) != len(set(self.team_ids)):
            await interaction.response.send_message(
                "One or more selected teams are no longer registered in this group.",
                ephemeral=True,
            )
            return

        preview = discord.Embed(
            title="Confirm Team Qualification",
            description=(
                f"**YOU QUALIFY FOR**\n{discord.utils.escape_markdown(position)}\n\n"
                f"**LOBBY {self.lobby_number} (GROUP {self.group_number}) - RESULTS**\n"
                f"**DATE:** {parsed_date.strftime('%d %B %Y').upper()}\n\n"
                "**QUALIFIED TEAMS**\n"
                + "\n".join(
                    f"- {discord.utils.escape_markdown(team['team_name'])}"
                    for team in selected_teams
                )
            ),
            color=discord.Color.gold(),
        )
        await interaction.response.send_message(
            embed=preview,
            view=QualifyConfirmView(
                self.cog,
                self.guild_id,
                self.lobby_number,
                self.group_number,
                self.admin_id,
                self.team_ids,
                position,
                parsed_date.strftime("%d %B %Y").upper(),
            ),
            ephemeral=True,
        )


class QualifyConfirmView(discord.ui.View):
    def __init__(
        self,
        cog: Scrims,
        guild_id: int,
        lobby_number: int,
        group_number: int,
        admin_id: int,
        team_ids: list[str],
        position: str,
        date_text: str,
    ):
        super().__init__(timeout=180)
        self.cog = cog
        self.guild_id = guild_id
        self.lobby_number = lobby_number
        self.group_number = group_number
        self.admin_id = admin_id
        self.team_ids = team_ids
        self.position = position
        self.date_text = date_text
        self._confirmed = False

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success)
    async def confirm(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or interaction.user.id != self.admin_id
            or not isinstance(interaction.user, discord.Member)
            or not self.cog.has_idp_admin_role(
                self.guild_id,
                self.lobby_number,
                interaction.user,
            )
        ):
            await interaction.response.send_message(
                "you dont have idp admin role",
                ephemeral=True,
            )
            return

        if self._confirmed:
            await interaction.response.send_message(
                "This qualification has already been confirmed.",
                ephemeral=True,
            )
            return
        self._confirmed = True
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            channel = await self.cog.publish_qualified_teams(
                interaction.guild,
                interaction.user,
                lobby_number=self.lobby_number,
                group_number=self.group_number,
                team_ids=self.team_ids,
                position=self.position,
                date_text=self.date_text,
            )
        except LookupError as error:
            self._confirmed = False
            await interaction.followup.send(str(error), ephemeral=True)
            return
        except (discord.Forbidden, discord.HTTPException):
            self._confirmed = False
            logger.exception(
                "Could not publish qualified teams for guild %s lobby %s group %s.",
                self.guild_id,
                self.lobby_number,
                self.group_number,
            )
            await interaction.followup.send(
                "I couldn't post the qualification result. Check my channel permissions and try again.",
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            f"Qualification results were posted in {channel.mention}.",
            ephemeral=True,
        )


class PunishView(discord.ui.View):
    def __init__(
        self,
        cog: Scrims,
        guild_id: int,
        lobby_number: int,
        group_number: int,
    ):
        super().__init__(timeout=None)
        self.add_item(
            PunishButton(cog, guild_id, lobby_number, group_number)
        )
        self.add_item(
            RefreshButton(cog, guild_id, lobby_number, group_number)
        )
        self.add_item(
            QualifyButton(cog, guild_id, lobby_number, group_number)
        )


class RegistrationView(discord.ui.View):
    def __init__(
        self,
        cog: Scrims,
        *,
        lobby_number: int | None = 1,
        guild_id: int | None = None,
    ):
        super().__init__(timeout=None)
        self.cog = cog
        self.lobby_number = lobby_number
        self.guild_id = guild_id
        scrim = (
            cog.get_lobby(guild_id, lobby_number)
            if guild_id is not None and lobby_number is not None
            else None
        )
        groups = get_scrim_groups(scrim) if scrim else []
        if not groups:
            groups = [{
                "group_number": 1,
                "slots": min(scrim.get("slots", 12), 12) if scrim else 12,
            }]
        for group in groups[:MAX_GROUPS_PER_LOBBY]:
            group_number = int(group["group_number"])
            namespace = (
                f"scrims:{guild_id}:{lobby_number}:{group_number}:register"
                if guild_id is not None and lobby_number is not None
                else "scrims:register"
            )
            self.add_item(
                RegistrationGroupButton(
                    cog,
                    group_number=group_number,
                    lobby_number=lobby_number,
                    guild_id=guild_id,
                    custom_id=namespace,
                )
            )

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
        item: discord.ui.Item[Any],
    ) -> None:
        logger.error(
            "Registration component %s failed in guild %s.",
            item.custom_id,
            interaction.guild_id,
            exc_info=(type(error), error, error.__traceback__),
        )
        await _send_temporary_interaction_message(
            interaction,
            "I couldn't open registration right now. Please try again, and contact a server administrator if it continues.",
        )


class RegistrationGroupButton(discord.ui.Button):
    def __init__(
        self,
        cog: Scrims,
        *,
        group_number: int,
        lobby_number: int | None,
        guild_id: int | None,
        custom_id: str,
    ):
        super().__init__(
            label=f"GROUP {group_number}",
            emoji=GROUP_BUTTON_EMOJI,
            style=discord.ButtonStyle.success,
            custom_id=custom_id,
        )
        self.cog = cog
        self.group_number = group_number
        self.lobby_number = lobby_number
        self.guild_id = guild_id

    async def callback(self, interaction: discord.Interaction) -> None:
        if (
            interaction.guild is None
            or (
                self.guild_id is not None
                and interaction.guild.id != self.guild_id
            )
        ):
            await _send_temporary_interaction_message(
                interaction,
                "This button only works in the server where the lobby was created.",
            )
            return
        lobby_number = self.lobby_number
        if lobby_number is None:
            scrim = self.cog.get_lobby(interaction.guild.id)
            lobby_number = scrim.get("lobby_number", 1) if scrim else 1
        if self.cog.find_member_team(
            interaction.guild.id,
            interaction.user.id,
            lobby_number=lobby_number,
            group_number=self.group_number,
        ) is not None:
            already_registered = discord.Embed(
                description=f"{interaction.user.mention} You're already registered in this lobby.",
                color=discord.Color.red(),
            )
            await _send_temporary_interaction_message(
                interaction,
                embed=already_registered,
                allowed_mentions=discord.AllowedMentions(users=[interaction.user]),
            )
            return
        if self.cog.is_registration_banned(interaction.guild.id, interaction.user.id):
            await _send_temporary_interaction_message(
                interaction,
                "You are currently banned from scrim registration.",
            )
            return
        if self.cog.are_group_slots_full(
            interaction.guild.id,
            lobby_number,
            self.group_number,
        ):
            await _send_temporary_interaction_message(
                interaction,
                f"Group {self.group_number} slots are full. Registration is closed.",
            )
            return
        if not self.cog.is_registration_open(
            interaction.guild.id,
            lobby_number,
            self.group_number,
        ):
            scrim = self.cog.get_lobby(interaction.guild.id, lobby_number) or {}
            opening_time = scrim.get("open_time", "Not set")
            await _send_temporary_interaction_message(
                interaction,
                f"Registration for Group {self.group_number} is not open yet. "
                f"It opens today at {opening_time}.",
            )
            return
        await interaction.response.send_modal(
            TeamRegistrationModal(
                self.cog,
                interaction.guild,
                interaction.user.id,
                lobby_number,
                self.group_number,
            )
        )


class SlotsModal(discord.ui.Modal, title="Set Scrim Slots"):
    slots_input = discord.ui.TextInput(
        label="Maximum slots (2-2000)",
        placeholder="Enter a number from 2 to 2000",
        min_length=1,
        max_length=4,
    )

    def __init__(self, panel: ScrimSetupView):
        super().__init__(timeout=180)
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        value = self.slots_input.value.strip()
        if not value.isdecimal() or not 2 <= int(value) <= 2000:
            await interaction.response.send_message("Slots must be a number from 2 to 2000.", ephemeral=True)
            return
        await self.panel.set_value(interaction, "slots", int(value))


class ScrimNameModal(discord.ui.Modal, title="Set Scrim Name"):
    name_input = discord.ui.TextInput(
        label="Scrim name",
        placeholder="Enter the scrim name",
        max_length=100,
    )

    def __init__(self, panel: ScrimSetupView):
        super().__init__(timeout=180)
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        name = self.name_input.value.strip()
        if not name:
            await interaction.response.send_message("Scrim name cannot be empty.", ephemeral=True)
            return
        await self.panel.set_value(interaction, "name", name)


class ScrimTimeModal(discord.ui.Modal):
    time_input = discord.ui.TextInput(
        label="Time",
        placeholder="10:00am or 12:00pm",
        max_length=12,
    )

    def __init__(self, panel: ScrimSetupView, setting_key: str, title: str):
        super().__init__(title=title, timeout=180)
        self.panel = panel
        self.setting_key = setting_key

    async def on_submit(self, interaction: discord.Interaction) -> None:
        normalized_time = normalize_scrim_time(self.time_input.value)
        if normalized_time is None:
            await interaction.response.send_message("EANTER VALID TIME", ephemeral=True)
            return
        await self.panel.set_value(interaction, self.setting_key, normalized_time)


class ScrimTimePromptView(discord.ui.View):
    def __init__(self, panel: ScrimSetupView, setting_key: str):
        super().__init__(timeout=180)
        self.panel = panel
        self.setting_key = setting_key

    @discord.ui.button(label="Enter Time", style=discord.ButtonStyle.primary)
    async def enter_time(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if self.setting_key == "open_time":
            title = "Set Daily Registration Open Time"
        else:
            title = "Set Auto Reg-Off Time"
        await interaction.response.send_modal(
            ScrimTimeModal(self.panel, self.setting_key, title)
        )


class ScrimGroupModal(discord.ui.Modal, title="Create Group"):
    group_number_input = discord.ui.TextInput(
        label="Group number",
        placeholder="Enter the group number",
        max_length=3,
    )
    time_input = discord.ui.TextInput(
        label="Time",
        placeholder="10:00am or 12:00pm",
        max_length=12,
    )
    slots_input = discord.ui.TextInput(
        label="Slots",
        placeholder="Enter 1 to 12 slots",
        max_length=4,
    )
    matches_input = discord.ui.TextInput(
        label="Matches",
        placeholder="Enter 1 to 10 matches",
        max_length=2,
    )

    def __init__(
        self,
        panel: ScrimSetupView | None = None,
        *,
        cog: Scrims | None = None,
        guild: discord.Guild | None = None,
        lobby_number: int | None = None,
    ):
        super().__init__(timeout=180)
        self.panel = panel
        self.cog = panel.cog if panel is not None else cog
        self.guild = panel.guild if panel is not None else guild
        self.lobby_number = (
            panel.scrim.get("lobby_number", 1)
            if panel is not None
            else lobby_number
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if self.panel is None and (
            interaction.guild is None
            or not isinstance(interaction.user, discord.Member)
            or not interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "Only server administrators can create scrim groups.",
                ephemeral=True,
            )
            return

        if self.cog is None or self.guild is None or interaction.guild_id != self.guild.id:
            await interaction.response.send_message(
                "This group form is no longer connected to its scrim lobby.",
                ephemeral=True,
            )
            return

        group_number = self.group_number_input.value.strip()
        if not group_number.isdecimal() or int(group_number) < 1:
            await interaction.response.send_message(
                "Enter a valid group number.",
                ephemeral=True,
            )
            return

        group_time = normalize_scrim_time(self.time_input.value)
        if group_time is None:
            await interaction.response.send_message("EANTER VALID TIME", ephemeral=True)
            return

        slots = self.slots_input.value.strip()
        if not slots.isdecimal() or not 1 <= int(slots) <= 12:
            await interaction.response.send_message(
                "Slots must be a number from 1 to 12.",
                ephemeral=True,
            )
            return

        matches = self.matches_input.value.strip()
        if not matches.isdecimal() or not 1 <= int(matches) <= 10:
            await interaction.response.send_message(
                "Matches must be between 1 and 10.",
                ephemeral=True,
            )
            return

        group_settings = {
            "group_number": int(group_number),
            "time": group_time,
            "slots": int(slots),
            "matches": int(matches),
        }
        current_groups = (
            get_scrim_groups(self.panel.scrim)
            if self.panel is not None and self.panel.is_new
            else get_scrim_groups(
                self.cog.get_lobby(self.guild.id, self.lobby_number) or {}
            )
        )
        if len(current_groups) >= MAX_GROUPS_PER_LOBBY:
            await interaction.response.send_message(
                "A lobby can have at most 3 groups.",
                ephemeral=True,
            )
            return
        if any(
            group["group_number"] == group_settings["group_number"]
            for group in current_groups
        ):
            await interaction.response.send_message(
                "That group number already exists in this lobby.",
                ephemeral=True,
            )
            return

        if self.panel is not None and self.panel.is_new:
            self.panel.scrim["groups"] = [*current_groups, group_settings]
        else:
            try:
                self.cog.add_scrim_group(
                    self.guild.id,
                    group_settings,
                    lobby_number=self.lobby_number,
                )
            except ValueError as error:
                await interaction.response.send_message(str(error), ephemeral=True)
                return
            except ScrimStorageError:
                await interaction.response.send_message(
                    "I couldn't save this group locally. Please try again.",
                    ephemeral=True,
                )
                return

        if self.panel is not None:
            if not self.panel.is_new:
                self.panel.scrim = copy.deepcopy(
                    self.cog.get_lobby(self.guild.id, self.lobby_number)
                )
            if self.panel.message is not None:
                await self.panel.message.edit(
                    embed=make_setup_embed(self.panel.scrim),
                    view=self.panel,
                )
            if not self.panel.is_new:
                if not await self.cog.refresh_registration_embed(
                    self.guild,
                    lobby_number=self.lobby_number,
                ):
                    await interaction.response.send_message(
                        "The group was saved, but I couldn't update the registration embed. Check that the registration message still exists.",
                        ephemeral=True,
                    )
                    return
        else:
            registration_updated = await self.cog.refresh_registration_embed(
                self.guild,
                lobby_number=self.lobby_number,
            )
            if not registration_updated:
                await interaction.response.send_message(
                    f"Group {group_settings['group_number']} was saved, but I couldn't update the registration embed. Check that the registration message still exists.",
                    ephemeral=True,
                )
                return
        if not (self.panel is not None and self.panel.is_new):
            try:
                await self.cog.refresh_slotlist_embed(
                    self.guild,
                    lobby_number=self.lobby_number,
                )
            except (ScrimStorageError, discord.Forbidden, discord.HTTPException, LookupError):
                await interaction.response.send_message(
                    f"Group {group_settings['group_number']} was saved, but I couldn't refresh the slot list.",
                    ephemeral=True,
                )
                return

        if self.panel is not None and self.panel.is_new:
            confirmation = (
                f"Group {group_settings['group_number']} added to setup for Lobby "
                f"{self.lobby_number or 1}. Click Save Scrim to publish it."
            )
        else:
            confirmation = (
                f"Group {group_settings['group_number']} created for Lobby "
                f"{self.lobby_number or 1}."
            )
        await interaction.response.send_message(confirmation, ephemeral=True)


class ScrimLobbySelect(discord.ui.Select):
    def __init__(self, cog: Scrims, guild: discord.Guild):
        lobbies = cog.get_lobbies(guild.id)
        super().__init__(
            placeholder="Select a lobby",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label=f"Lobby {scrim.get('lobby_number', 1)}",
                    value=str(scrim.get("lobby_number", 1)),
                )
                for scrim in lobbies[:25]
            ],
        )
        self.cog = cog
        self.guild = guild

    async def callback(self, interaction: discord.Interaction) -> None:
        if (
            interaction.guild_id != self.guild.id
            or not isinstance(interaction.user, discord.Member)
            or not interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "Only server administrators can manage scrim groups.",
                ephemeral=True,
            )
            return
        try:
            lobby_number = int(self.values[0])
        except (IndexError, ValueError):
            await interaction.response.send_message(
                "That lobby selection is invalid. Run `Dg` again.",
                ephemeral=True,
            )
            return
        scrim = self.cog.get_lobby(self.guild.id, lobby_number)
        if scrim is None:
            await interaction.response.send_message(
                "That lobby no longer exists. Run `Dg` again.",
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(
            embed=discord.Embed(
                title=f"Lobby {lobby_number}",
                description="Click Create Group button to create your next group.",
                color=discord.Color.blurple(),
            ),
            view=CreateScrimGroupView(self.cog, self.guild, lobby_number),
        )


class ScrimLobbyPickerView(discord.ui.View):
    def __init__(self, cog: Scrims, guild: discord.Guild):
        super().__init__(timeout=180)
        self.cog = cog
        self.guild = guild
        self.add_item(ScrimLobbySelect(cog, guild))


class CreateScrimGroupView(discord.ui.View):
    def __init__(self, cog: Scrims, guild: discord.Guild, lobby_number: int):
        super().__init__(timeout=180)
        self.cog = cog
        self.guild = guild
        self.lobby_number = lobby_number

    @discord.ui.button(label="Create Group", style=discord.ButtonStyle.success)
    async def create_group(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if (
            interaction.guild_id != self.guild.id
            or not isinstance(interaction.user, discord.Member)
            or not interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "Only server administrators can create scrim groups.",
                ephemeral=True,
            )
            return
        scrim = self.cog.get_lobby(self.guild.id, self.lobby_number)
        if scrim is None:
            await interaction.response.send_message(
                "This scrim lobby no longer exists. Run `Dg` again.",
                ephemeral=True,
            )
            return
        if len(get_scrim_groups(scrim)) >= MAX_GROUPS_PER_LOBBY:
            await interaction.response.send_message(
                "This lobby already has the maximum of 3 groups.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(
            ScrimGroupModal(
                cog=self.cog,
                guild=self.guild,
                lobby_number=self.lobby_number,
            )
        )


class ScrimLobbyModal(discord.ui.Modal, title="Set Lobby"):
    lobby_number = discord.ui.TextInput(
        label="Lobby number (1-10)",
        placeholder="Enter a number from 1 to 10",
        max_length=2,
    )

    def __init__(self, panel: ScrimSetupView):
        super().__init__(timeout=180)
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        value = self.lobby_number.value.strip()
        if not value.isdecimal() or not 1 <= int(value) <= 10:
            await interaction.response.send_message(
                "Lobby number must be between 1 and 10.",
                ephemeral=True,
            )
            return
        await self.panel.set_value(interaction, "lobby_number", int(value))


class ScrimRolePicker(discord.ui.View):
    def __init__(self, panel: ScrimSetupView):
        super().__init__(timeout=120)
        self.panel = panel
        self.add_item(discord.ui.RoleSelect(placeholder="Choose the role given after registration"))
        self.children[0].callback = self.select_role

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member) or not has_scrims_permission(interaction.user):
            await interaction.response.send_message("Only server managers can change scrim setup.", ephemeral=True)
            return False
        return True

    async def select_role(self, interaction: discord.Interaction) -> None:
        role = self.children[0].values[0]
        guild = interaction.guild
        bot_member = guild.me if guild else None
        if guild is None or bot_member is None or role.is_default() or role.managed or role >= bot_member.top_role:
            await interaction.response.edit_message(
                content="Choose a regular role below the bot's highest role.",
                view=None,
            )
            return
        await self.panel.set_value(interaction, "assigned_role_id", role.id)
        await interaction.edit_original_response(content=f"Assigned role set to {role.mention}.", view=None)


class GroupChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, group_view: GroupManagementView):
        super().__init__(
            placeholder="Choose the group slot-list channel",
            channel_types=[discord.ChannelType.text],
            min_values=1,
            max_values=1,
        )
        self.group_view = group_view

    async def callback(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        selected = self.values[0]
        channel = guild.get_channel(selected.id) if guild is not None else None
        if channel is None and guild is not None:
            try:
                channel = await guild.fetch_channel(selected.id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                "I couldn't resolve that text channel. Please select it again.",
                ephemeral=True,
            )
            return
        await self.group_view.set_group_setting(
            interaction,
            "group_channel_id",
            channel.id,
        )


class GroupManagementView(discord.ui.View):
    def __init__(self, setup_view: ScrimSetupView):
        super().__init__(timeout=300)
        self.setup_view = setup_view
        self.cog = setup_view.cog
        self.guild = setup_view.guild

    def make_embed(self) -> discord.Embed:
        scrim = self.setup_view.scrim
        channel_id = scrim.get("group_channel_id")
        channel = self.guild.get_channel(channel_id) if channel_id else None
        channel_display = (
            f"{channel.mention} (`{channel.id}`)"
            if isinstance(channel, discord.TextChannel)
            else (f"<#{channel_id}> (`{channel_id}`)" if channel_id else "Not set")
        )
        embed = discord.Embed(
            title="Scrims Group Management",
            description="Use group list to post group/slotlist in channel.",
            color=discord.Color.blurple(),
        )
        embed.add_field(
            name="🇦 Ping Role @everyone",
            value="Yes" if scrim.get("group_ping_everyone", False) else "No",
            inline=False,
        )
        embed.add_field(name="Channel", value=channel_display, inline=False)
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.guild_id != self.guild.id
            or not isinstance(interaction.user, discord.Member)
            or not has_scrims_permission(interaction.user)
        ):
            await interaction.response.send_message(
                "Only a server manager can use group management.",
                ephemeral=True,
            )
            return False
        return True

    async def set_group_setting(
        self,
        interaction: discord.Interaction,
        key: str,
        value: Any,
    ) -> None:
        if self.setup_view.is_new:
            self.setup_view.scrim[key] = value
        else:
            try:
                lobby_number = self.setup_view.scrim.get("lobby_number", 1)
                self.cog.set_setup_value(
                    self.guild.id,
                    key,
                    value,
                    lobby_number=lobby_number,
                )
                self.setup_view.scrim = copy.deepcopy(
                    self.cog.get_lobby(self.guild.id, lobby_number)
                )
            except ScrimStorageError:
                await interaction.response.send_message(
                    "I couldn't save this group setting. Please try again.",
                    ephemeral=True,
                )
                return

        setup_panel_warning: str | None = None
        if self.setup_view.message is not None:
            try:
                await self.setup_view.message.edit(
                    embed=make_setup_embed(self.setup_view.scrim),
                    view=self.setup_view,
                )
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                setup_panel_warning = "The setting was saved, but I couldn't refresh the setup panel."
        await interaction.response.edit_message(embed=self.make_embed(), view=self)
        if setup_panel_warning:
            await interaction.followup.send(setup_panel_warning, ephemeral=True)

    @discord.ui.button(
        label="Ping @everyone",
        emoji="🇦",
        style=discord.ButtonStyle.secondary,
        row=1,
    )
    async def toggle_everyone(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        currently_enabled = self.setup_view.scrim.get(
            "group_ping_everyone",
            False,
        )
        await self.set_group_setting(
            interaction,
            "group_ping_everyone",
            not currently_enabled,
        )

    @discord.ui.button(
        label="Channel Set",
        style=discord.ButtonStyle.primary,
        row=1,
    )
    async def channel_set(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_message(
            "Select the channel for the group slot list.",
            view=GroupChannelPicker(self),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Send",
        style=discord.ButtonStyle.success,
        row=1,
    )
    async def send_group_list(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        scrim = self.setup_view.scrim
        if scrim is None or len(scrim["teams"]) < scrim["slots"]:
            await interaction.response.send_message(
                "Your scrims slots are not full, please do not use this button at this time.",
                ephemeral=True,
            )
            return

        channel_id = self.setup_view.scrim.get("group_channel_id")
        channel = self.guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                "Set a valid text channel before sending the group list.",
                ephemeral=True,
            )
            return

        embeds = make_group_embeds(scrim["teams"])
        if not embeds:
            await interaction.response.send_message(
                "There are no registered teams to post.",
                ephemeral=True,
            )
            return

        ping_everyone = self.setup_view.scrim.get(
            "group_ping_everyone",
            False,
        )
        await interaction.response.defer(ephemeral=True, thinking=True)
        for group_number, embed in enumerate(embeds, start=1):
            try:
                await channel.send(
                    content="@everyone" if ping_everyone else None,
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions(
                        everyone=ping_everyone
                    ),
                )
            except (discord.Forbidden, discord.HTTPException):
                await interaction.followup.send(
                    f"I couldn't post Group {group_number}. Check my permissions in {channel.mention}.",
                    ephemeral=True,
                )
                return
        await interaction.followup.send(
            f"Posted {len(embeds)} group embed(s) in {channel.mention}.",
            ephemeral=True,
        )


class GroupChannelPicker(discord.ui.View):
    def __init__(self, group_view: GroupManagementView):
        super().__init__(timeout=180)
        self.group_view = group_view
        self.add_item(GroupChannelSelect(group_view))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await self.group_view.interaction_check(interaction)


class ScrimSetupView(discord.ui.View):
    def __init__(
        self,
        cog: Scrims,
        guild: discord.Guild,
        scrim: dict[str, Any],
        *,
        is_new: bool = False,
    ):
        super().__init__(timeout=900)
        self.cog = cog
        self.guild = guild
        self.scrim = copy.deepcopy(scrim)
        self.is_new = is_new
        self.message: discord.Message | None = None
        if not is_new:
            self.set_lobby.disabled = True

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member) or not has_scrims_permission(interaction.user):
            await interaction.response.send_message(
                f"{interaction.user.mention} You need Manage Server or Administrator permission.",
                ephemeral=True,
            )
            return False
        return True

    async def set_value(self, interaction: discord.Interaction, key: str, value: Any) -> None:
        if self.is_new:
            self.scrim[key] = value
            configured = self.scrim.setdefault("configured", [])
            if key not in configured:
                configured.append(key)
        else:
            try:
                lobby_number = self.scrim.get("lobby_number", 1)
                self.cog.set_setup_value(
                    self.guild.id,
                    key,
                    value,
                    lobby_number=lobby_number,
                )
                self.scrim = copy.deepcopy(
                    self.cog.get_lobby(self.guild.id, lobby_number)
                )
            except ScrimStorageError:
                await interaction.response.send_message(
                    "I couldn't save this setting locally. Please try again.",
                    ephemeral=True,
                )
                return

        if self.message is not None:
            await self.message.edit(embed=make_setup_embed(self.scrim), view=self)
        if interaction.response.is_done():
            await interaction.followup.send("Scrim setup updated.", ephemeral=True)
        else:
            await interaction.response.send_message("Scrim setup updated.", ephemeral=True)

    async def request_channel(
        self,
        interaction: discord.Interaction,
        setting_key: str,
        prompt: str,
    ) -> None:
        channel = interaction.channel
        guild = interaction.guild
        if guild is None or not isinstance(channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                "Set the channel from a server text channel.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(prompt, ephemeral=True)
        try:
            reply = await self.cog.bot.wait_for(
                "message",
                timeout=120,
                check=lambda message: (
                    message.author.id == interaction.user.id
                    and message.channel.id == channel.id
                    and message.guild is not None
                    and message.guild.id == guild.id
                ),
            )
        except TimeoutError:
            await interaction.followup.send(
                "Channel selection timed out. Press the button and mention a channel again.",
                ephemeral=True,
            )
            return

        mentions = CHANNEL_MENTION_PATTERN.findall(reply.content)
        if len(mentions) != 1:
            await interaction.followup.send(
                "Mention exactly one text channel, for example `#scrim-registration`.",
                ephemeral=True,
            )
            return
        channel_id = int(mentions[0])
        selected_channel = guild.get_channel(channel_id)
        if selected_channel is None:
            try:
                selected_channel = await guild.fetch_channel(channel_id)
            except discord.NotFound:
                await interaction.followup.send(
                    "That channel does not exist in this server.",
                    ephemeral=True,
                )
                return
            except (discord.Forbidden, discord.HTTPException):
                await interaction.followup.send(
                    "I couldn't verify that channel. Check my permissions and try again.",
                    ephemeral=True,
                )
                return
        if not isinstance(selected_channel, discord.TextChannel):
            await interaction.followup.send(
                "That channel is not a text channel in this server.",
                ephemeral=True,
            )
            return
        await self.set_value(interaction, setting_key, selected_channel.id)

    @discord.ui.button(label="Assigned role", emoji="1️⃣", style=discord.ButtonStyle.primary)
    async def set_role(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_message(
            "Select the role to give registered captains.",
            view=ScrimRolePicker(self),
            ephemeral=True,
        )

    @discord.ui.button(label="Slots", emoji="2️⃣", style=discord.ButtonStyle.primary)
    async def set_slots(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(SlotsModal(self))

    @discord.ui.button(label="Scrim Name", emoji="3️⃣", style=discord.ButtonStyle.primary)
    async def set_name(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(ScrimNameModal(self))

    @discord.ui.button(label="Set Lobby", style=discord.ButtonStyle.primary, row=1)
    async def set_lobby(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(ScrimLobbyModal(self))

    @discord.ui.button(label="Set Channel", style=discord.ButtonStyle.primary, row=2)
    async def set_registration_channel(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self.request_channel(
            interaction,
            "registration_channel_id",
            "Mention the channel where the scrim registration embed should be posted.",
        )

    @discord.ui.button(label="Set Slotlist Channel", style=discord.ButtonStyle.primary, row=2)
    async def set_slotlist_channel(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self.request_channel(
            interaction,
            "slotlist_channel_id",
            "Mention the channel where the live scrim slot list should be posted.",
        )

    @discord.ui.button(label="Open Time", style=discord.ButtonStyle.primary, row=1)
    async def set_open_time(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        prompt = discord.Embed(
            title="At what time do you want me to open registrations daily?",
            description=(
                "Set time like this: 10:00am, 12:00pm\n\n"
                "Time is according to India Standard Time (UTC+05:00)."
            ),
            color=discord.Color.blurple(),
        )
        await interaction.response.send_message(
            embed=prompt,
            view=ScrimTimePromptView(self, "open_time"),
            ephemeral=True,
        )

    @discord.ui.button(label="Auto reg off", style=discord.ButtonStyle.primary, row=1)
    async def set_auto_reg_off_time(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        prompt = discord.Embed(
            title="Enter time do you want to auto close registration",
            description="Set time like this: 10:00am, 12:00pm",
            color=discord.Color.blurple(),
        )
        await interaction.response.send_message(
            embed=prompt,
            view=ScrimTimePromptView(self, "auto_reg_off_time"),
            ephemeral=True,
        )

    @discord.ui.button(label="Manage Group", style=discord.ButtonStyle.primary, row=1)
    async def manage_group(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        scrim = self.scrim
        if scrim is None or len(scrim["teams"]) < scrim["slots"]:
            await interaction.response.send_message(
                "Your scrims slots are not full, please do not use this button at this time.",
                ephemeral=True,
            )
            return
        group_view = GroupManagementView(self)
        await interaction.response.send_message(
            embed=group_view.make_embed(),
            view=group_view,
            ephemeral=True,
        )

    @discord.ui.button(label="Set Group", style=discord.ButtonStyle.primary, row=1)
    async def set_group(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(ScrimGroupModal(self))

    @discord.ui.button(label="Save Scrim", style=discord.ButtonStyle.success, row=3)
    async def save_scrim(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not {"name", "slots", "assigned_role_id"}.issubset(self.scrim.get("configured", [])):
            await interaction.response.send_message(
                "Set the assigned role, slots, and scrim name before saving.",
                ephemeral=True,
            )
            return
        lobby_number = self.scrim.get("lobby_number")
        if not isinstance(lobby_number, int) or not 1 <= lobby_number <= 10:
            await interaction.response.send_message(
                "Set a unique lobby number from 1 to 10 before saving.",
                ephemeral=True,
            )
            return
        if self.is_new and self.cog.get_lobby(self.guild.id, lobby_number) is not None:
            await interaction.response.send_message(
                f"Lobby {lobby_number} already exists. Choose another lobby number.",
                ephemeral=True,
            )
            return
        if not isinstance(
            self.guild.get_channel(self.scrim.get("registration_channel_id")),
            discord.TextChannel,
        ):
            await interaction.response.send_message(
                "Set a valid registration channel with Set Channel before saving.",
                ephemeral=True,
            )
            return
        if not isinstance(
            self.guild.get_channel(self.scrim.get("slotlist_channel_id")),
            discord.TextChannel,
        ):
            await interaction.response.send_message(
                "Set a valid slot-list channel before saving.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            idp_admin_role = await self.cog.ensure_idp_admin_role(self.guild)
            self.scrim["idp_admin_role_id"] = idp_admin_role.id
            if self.is_new:
                self.scrim = await self.cog.create_scrim_channels(
                    self.guild,
                    interaction.user,
                    self.scrim,
                )
                self.is_new = False
            else:
                await self.cog.ensure_existing_scrim_channels(
                    self.guild,
                    lobby_number=lobby_number,
                )
                self.scrim = copy.deepcopy(
                    self.cog.get_lobby(self.guild.id, lobby_number)
                )
                self.cog.set_setup_value(
                    self.guild.id,
                    "idp_admin_role_id",
                    idp_admin_role.id,
                    lobby_number=lobby_number,
                )
                self.scrim = copy.deepcopy(
                    self.cog.get_lobby(self.guild.id, lobby_number)
                )
            if not isinstance(interaction.user, discord.Member):
                raise ValueError("A server member must save the scrim setup.")
            if idp_admin_role not in interaction.user.roles:
                await interaction.user.add_roles(
                    idp_admin_role,
                    reason="Scrim setup administrator",
                )
            await self.cog.publish_registration_if_ready(
                self.guild,
                lobby_number=lobby_number,
            )
        except ValueError as error:
            await interaction.followup.send(
                str(error),
                ephemeral=True,
            )
            return
        except (ScrimStorageError, discord.Forbidden, discord.HTTPException, LookupError):
            await interaction.followup.send(
                "I couldn't finish saving the scrim. Check my channel permissions and try again.",
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            "Scrim saved and registration published.",
            ephemeral=True,
        )
        if self.message is not None:
            try:
                await self.message.edit(
                    embed=make_scrims_manager_embed(
                        self.cog.scrims.get(str(self.guild.id))
                    ),
                    view=ScrimManagerView(self.cog, self.guild),
                )
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                await interaction.followup.send(
                    "The scrim was saved, but I couldn't refresh the Scrims Manager panel.",
                    ephemeral=True,
                )


class ScrimManagerView(discord.ui.View):
    def __init__(self, cog: Scrims, guild: discord.Guild):
        super().__init__(timeout=900)
        self.cog = cog
        self.guild = guild

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.guild_id != self.guild.id
            or not isinstance(interaction.user, discord.Member)
            or not has_scrims_permission(interaction.user)
        ):
            await interaction.response.send_message(
                "You need Manage Server or Administrator permission to manage scrims.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(
        label="Create Scrim",
        style=discord.ButtonStyle.success,
    )
    async def create_scrim(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        setup_view = ScrimSetupView(
            self.cog,
            self.guild,
            {
                "name": "Scrim",
                "slots": 16,
                "assigned_role_id": None,
                "configured": [],
            },
            is_new=True,
        )
        await interaction.response.edit_message(
            embed=make_setup_embed(setup_view.scrim),
            view=setup_view,
        )
        setup_view.message = await interaction.original_response()


class DtmChannelPicker(discord.ui.View):
    def __init__(self, manager_view: DtmView):
        super().__init__(timeout=180)
        self.manager_view = manager_view
        self.add_item(DtmChannelSelect(manager_view))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await self.manager_view.interaction_check(interaction)


class DtmChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, manager_view: DtmView):
        super().__init__(
            placeholder="Select the Scrims Slot channel",
            channel_types=[discord.ChannelType.text],
            min_values=1,
            max_values=1,
        )
        self.manager_view = manager_view

    async def callback(self, interaction: discord.Interaction) -> None:
        selected_channel = self.values[0]
        guild = interaction.guild
        if (
            guild is None
            or guild.id != self.manager_view.guild_id
        ):
            await interaction.response.send_message(
                "Please select a text channel from this server.",
                ephemeral=True,
            )
            return

        channel = guild.get_channel(selected_channel.id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(selected_channel.id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                await interaction.response.send_message(
                    "I couldn't resolve that text channel. Please select it again.",
                    ephemeral=True,
                )
                return
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                "I couldn't resolve that text channel. Please select it again.",
                ephemeral=True,
            )
            return

        self.manager_view.selected_channel = channel
        await interaction.response.edit_message(
            content=f"Channel set to {channel.mention}.",
            view=None,
        )
        if self.manager_view.message is not None:
            try:
                await self.manager_view.message.edit(
                    embed=self.manager_view.make_embed(),
                    view=self.manager_view,
                )
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                await interaction.followup.send(
                    "The channel was selected, but I couldn't update the manager panel.",
                    ephemeral=True,
                )


class DtmView(discord.ui.View):
    def __init__(self, cog: Scrims, author_id: int, guild_id: int):
        super().__init__(timeout=300)
        self.cog = cog
        self.author_id = author_id
        self.guild_id = guild_id
        self.selected_channel: discord.TextChannel | None = None
        self.message: discord.Message | None = None

    def make_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="Scrims Slot Manager",
            description="Powered By Lord Dev",
            color=discord.Color.blurple(),
        )
        embed.add_field(
            name="Channel",
            value=self.selected_channel.mention if self.selected_channel else "Not set",
            inline=False,
        )
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the admin who opened this manager can use these buttons.",
                ephemeral=True,
            )
            return False
        if (
            not isinstance(interaction.user, discord.Member)
            or not interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "Administrator permission is required to use this manager.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Channel", style=discord.ButtonStyle.primary)
    async def set_channel(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await interaction.response.send_message(
            "Select the channel for the Scrims Slot embed.",
            view=DtmChannelPicker(self),
            ephemeral=True,
        )

    @discord.ui.button(label="Send", style=discord.ButtonStyle.success)
    async def send_name(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if self.selected_channel is None:
            await interaction.response.send_message(
                "Select a channel first using the Channel button.",
                ephemeral=True,
            )
            return

        try:
            await self.selected_channel.send(
                embed=make_slot_manager_embed(
                    self.cog.get_registration_channel_id(self.guild_id)
                ),
                view=ScrimsSlotView(self.cog),
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "I don't have permission to send embeds in that channel.",
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            await interaction.response.send_message(
                "The Scrims Slot embed could not be sent. Please try again.",
                ephemeral=True,
            )
            return

        await interaction.response.edit_message(
            content=f"Scrims Slot embed sent to {self.selected_channel.mention}.",
            embed=None,
            view=None,
        )


class UserTeamSelectView(discord.ui.View):
    def __init__(
        self,
        cog: Scrims,
        user_id: int,
        guild_id: int,
        teams: list[tuple[int, dict[str, Any]]],
        *,
        changing_name: bool | None,
    ):
        super().__init__(timeout=180)
        self.cog = cog
        self.user_id = user_id
        self.guild_id = guild_id
        self.changing_name = changing_name
        options = [
            discord.SelectOption(
                label=(
                    f"Lobby {team.get('lobby_number', 1)} "
                    f"Group {team.get('group_number', 1)} Slot {slot_number} - "
                    f"{team['team_name']}"
                )[:100],
                value=team["id"],
            )
            for slot_number, team in teams[:25]
        ]
        self.add_item(discord.ui.Select(
            placeholder="Select the slot to update",
            options=options,
            min_values=1,
            max_values=1,
        ))
        self.children[0].callback = self.select_team

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id or interaction.guild_id != self.guild_id:
            await interaction.response.send_message(
                "This slot menu belongs to another user or server.",
                ephemeral=True,
            )
            return False
        return True

    async def select_team(self, interaction: discord.Interaction) -> None:
        select = self.children[0]
        if not isinstance(select, discord.ui.Select):
            await interaction.response.send_message(
                "This slot menu is unavailable. Please try again.",
                ephemeral=True,
            )
            return
        team_id = select.values[0]
        if self.changing_name:
            await interaction.response.send_modal(
                ChangeTeamNameModal(self.cog, self.user_id, self.guild_id, team_id)
            )
            return
        await self.cog.cancel_user_team(interaction, self.user_id, team_id)


class ChangeTeamNameModal(discord.ui.Modal, title="Change your team name"):
    team_name = discord.ui.TextInput(
        label="Change your team name",
        placeholder="Write your team name",
        max_length=80,
    )

    def __init__(self, cog: Scrims, user_id: int, guild_id: int, team_id: str):
        super().__init__(timeout=180)
        self.cog = cog
        self.user_id = user_id
        self.guild_id = guild_id
        self.team_id = team_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or interaction.user.id != self.user_id
        ):
            await interaction.response.send_message(
                "This team-name form belongs to another user or server.",
                ephemeral=True,
            )
            return
        name = self.team_name.value.strip()
        if not name:
            await interaction.response.send_message(
                "Team name cannot be empty.",
                ephemeral=True,
            )
            return
        await self.cog.change_user_team_name(interaction, self.user_id, self.team_id, name)


class ScrimsSlotView(discord.ui.View):
    def __init__(self, cog: Scrims, *, namespace: str | None = None):
        super().__init__(timeout=None)
        self.cog = cog
        if namespace is not None:
            for child in self.children:
                if isinstance(child, discord.ui.Button) and child.custom_id is not None:
                    suffix = child.custom_id.rsplit(":", maxsplit=1)[-1]
                    child.custom_id = f"{namespace}:slot:{suffix}"

    @discord.ui.button(
        label="Cancel My Slot",
        style=discord.ButtonStyle.danger,
        custom_id="scrims_slot:cancel",
    )
    async def cancel_slot(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self.cog.respond_with_user_teams(interaction, changing_name=False)

    @discord.ui.button(
        label="My Slot",
        style=discord.ButtonStyle.primary,
        custom_id="scrims_slot:details",
    )
    async def show_slots(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self.cog.respond_with_user_teams(interaction, changing_name=None)

    @discord.ui.button(
        label="Change Team Name",
        style=discord.ButtonStyle.secondary,
        custom_id="scrims_slot:rename",
    )
    async def change_team_name(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self.cog.respond_with_user_teams(interaction, changing_name=True)


class Scrims(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.store_path = STORE_PATH
        self.scrims = self._load_scrims()
        self._last_registration_status: dict[str, bool] = {}

    def _load_scrims(self) -> dict[str, dict[str, Any]]:
        if not self.store_path.exists():
            return {}
        try:
            payload = json.loads(self.store_path.read_text(encoding="utf-8"))
            scrims = payload["scrims"]
            if not isinstance(scrims, dict):
                raise ValueError("The scrims entry must be an object.")
            for scrim in scrims.values():
                if isinstance(scrim, dict):
                    scrim.setdefault("lobby_number", 1)
            return scrims
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
            raise ScrimStorageError(
                f"Could not read scrim data from {self.store_path}."
            ) from error

    def _save_scrims(self) -> None:
        temporary_path: Path | None = None
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.store_path.parent,
                prefix="scrims-",
                suffix=".tmp",
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                json.dump(
                    {"version": 1, "scrims": self.scrims},
                    temporary_file,
                    ensure_ascii=False,
                    indent=2,
                )
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            os.replace(temporary_path, self.store_path)
        except OSError as error:
            raise ScrimStorageError("Could not save local scrim data.") from error
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink(missing_ok=True)

    async def cog_load(self) -> None:
        self.bot.add_view(self.make_registration_view(lobby_number=None))
        for guild_key in self.scrims:
            guild_id = int(guild_key)
            for lobby in self.get_lobbies(guild_id):
                lobby_number = lobby.get("lobby_number", 1)
                self.bot.add_view(
                    self.make_registration_view(
                        guild_id,
                        lobby_number,
                    )
                )
                groups = get_scrim_groups(lobby) or [{"group_number": 1}]
                for group in groups[:MAX_GROUPS_PER_LOBBY]:
                    self.bot.add_view(
                        PunishView(
                            self,
                            guild_id,
                            lobby_number,
                            int(group["group_number"]),
                        )
                    )
        self.bot.add_view(ScrimsSlotView(self))
        self._last_registration_status = {}
        self.refresh_registration_statuses.start()
        self.refresh_slotlist_controls.start()
        self.remove_group_roles_after_deadline.start()

    def cog_unload(self) -> None:
        self.refresh_registration_statuses.cancel()
        self.refresh_slotlist_controls.cancel()
        self.remove_group_roles_after_deadline.cancel()

    @staticmethod
    def _registration_key(guild_id: int, lobby_number: int) -> str:
        return f"{guild_id}:{lobby_number}"

    def get_lobbies(self, guild_id: int) -> list[dict[str, Any]]:
        root = self.scrims.get(str(guild_id))
        if root is None:
            return []
        lobbies = [root]
        additional = root.get("additional_lobbies", {})
        if isinstance(additional, dict):
            lobbies.extend(
                lobby for lobby in additional.values()
                if isinstance(lobby, dict)
            )
        return sorted(
            lobbies,
            key=lambda lobby: lobby.get("lobby_number", 1),
        )

    def get_lobby(
        self,
        guild_id: int,
        lobby_number: int | None = None,
    ) -> dict[str, Any] | None:
        root = self.scrims.get(str(guild_id))
        if root is None or lobby_number is None:
            return root
        if root.get("lobby_number", 1) == lobby_number:
            return root
        additional = root.get("additional_lobbies", {})
        lobby = additional.get(str(lobby_number)) if isinstance(additional, dict) else None
        return lobby if isinstance(lobby, dict) else None

    def make_registration_view(
        self,
        guild_id: int | None = None,
        lobby_number: int | None = 1,
    ) -> RegistrationView:
        return RegistrationView(
            self,
            lobby_number=lobby_number,
            guild_id=guild_id,
        )

    def _current_registration_status(self, scrim: dict[str, Any]) -> bool:
        if not is_registration_window_open(scrim):
            return False
        groups = get_scrim_groups(scrim)
        if groups:
            return not all(
                self._group_is_full(scrim, group)
                for group in groups
            )
        return len(scrim.get("teams", [])) < min(scrim.get("slots", 0), 12)

    @staticmethod
    def _group_is_full(
        scrim: dict[str, Any],
        group: dict[str, Any],
    ) -> bool:
        slots = group.get("slots")
        if not isinstance(slots, int) or slots < 1:
            return True
        team_count = sum(
            team.get("group_number", 1) == group["group_number"]
            for team in scrim.get("teams", [])
        )
        return team_count >= min(slots, 12)

    def are_all_group_slots_full(
        self,
        guild_id: int,
        lobby_number: int = 1,
    ) -> bool:
        scrim = self.get_lobby(guild_id, lobby_number)
        if scrim is None:
            return True
        groups = get_scrim_groups(scrim)
        if groups:
            return all(self._group_is_full(scrim, group) for group in groups)
        return len(scrim.get("teams", [])) >= min(scrim.get("slots", 0), 12)

    @tasks.loop(minutes=1)
    async def refresh_registration_statuses(self) -> None:
        for guild_key in list(self.scrims):
            guild = self.bot.get_guild(int(guild_key))
            if guild is None:
                continue
            for scrim in self.get_lobbies(int(guild_key)):
                lobby_number = scrim.get("lobby_number", 1)
                status_key = self._registration_key(int(guild_key), lobby_number)
                current_status = self._current_registration_status(scrim)
                if self._last_registration_status.get(status_key) == current_status:
                    continue
                await self.refresh_registration_embed(guild, lobby_number=lobby_number)

    @refresh_registration_statuses.before_loop
    async def before_refresh_registration_statuses(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(count=1)
    async def refresh_slotlist_controls(self) -> None:
        for guild_key in list(self.scrims):
            guild = self.bot.get_guild(int(guild_key))
            if guild is None:
                continue
            for scrim in self.get_lobbies(int(guild_key)):
                lobby_number = scrim.get("lobby_number", 1)
                try:
                    await self.refresh_slotlist_embed(
                        guild,
                        lobby_number=lobby_number,
                    )
                except (ScrimStorageError, LookupError, discord.Forbidden, discord.HTTPException):
                    logger.exception(
                        "Could not update slot-list controls for guild %s lobby %s.",
                        guild.id,
                        lobby_number,
                    )

    @refresh_slotlist_controls.before_loop
    async def before_refresh_slotlist_controls(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(minutes=1)
    async def remove_group_roles_after_deadline(self) -> None:
        now = datetime.now(INDIA_TIMEZONE)
        for guild_key in list(self.scrims):
            guild_id = int(guild_key)
            guild = self.bot.get_guild(guild_id)
            if guild is None:
                continue
            for scrim in self.get_lobbies(guild_id):
                lobby_number = scrim.get("lobby_number", 1)
                role_id = scrim.get("assigned_role_id")
                if not isinstance(role_id, int):
                    continue
                role = guild.get_role(role_id)
                if role is None:
                    logger.warning(
                        "Assigned scrim role %s is missing in guild %s; registrations will still be reset.",
                        role_id,
                        guild_id,
                    )

                removed_dates = scrim.setdefault(
                    "group_role_removal_dates",
                    {},
                )
                if not isinstance(removed_dates, dict):
                    logger.warning(
                        "Ignoring invalid group role-removal schedule in guild %s lobby %s.",
                        guild_id,
                        lobby_number,
                    )
                    continue

                for group in get_scrim_groups(scrim):
                    group_number = group.get("group_number")
                    group_time = group.get("time")
                    if not isinstance(group_number, int) or not isinstance(group_time, str):
                        continue
                    occurrence_date = group_role_removal_date(
                        group_time,
                        now=now,
                    )
                    if (
                        occurrence_date is None
                        or removed_dates.get(str(group_number)) == occurrence_date
                    ):
                        continue

                    member_ids = {
                        member_id
                        for team in scrim.get("teams", [])
                        if team.get("group_number", 1) == group_number
                        for member_id in team.get("member_ids", [])
                        if isinstance(member_id, int)
                    }
                    failed = False
                    for member_id in (member_ids if role is not None else set()):
                        member = guild.get_member(member_id)
                        if member is None:
                            try:
                                member = await guild.fetch_member(member_id)
                            except discord.NotFound:
                                continue
                            except (discord.Forbidden, discord.HTTPException):
                                logger.warning(
                                    "Could not fetch scrim member %s to remove role in guild %s.",
                                    member_id,
                                    guild_id,
                                    exc_info=True,
                                )
                                failed = True
                                continue
                        if role not in member.roles:
                            continue
                        try:
                            await member.remove_roles(
                                role,
                                reason=(
                                    f"Scrim Group {group_number} ended one hour after "
                                    f"its scheduled time"
                                ),
                            )
                        except (discord.Forbidden, discord.HTTPException):
                            logger.warning(
                                "Could not remove assigned role %s from member %s after Group %s.",
                                role_id,
                                member_id,
                                group_number,
                                exc_info=True,
                            )
                            failed = True

                    if failed:
                        continue

                    previous_teams = scrim.get("teams", [])
                    scrim["teams"] = [
                        team
                        for team in previous_teams
                        if team.get("group_number", 1) != group_number
                    ]
                    try:
                        self._save_scrims()
                    except ScrimStorageError:
                        scrim["teams"] = previous_teams
                        logger.exception(
                            "Could not reset registrations for guild %s lobby %s group %s.",
                            guild_id,
                            lobby_number,
                            group_number,
                        )
                        continue

                    try:
                        await self.refresh_slotlist_embed(
                            guild,
                            lobby_number=lobby_number,
                        )
                        if not await self.refresh_registration_embed(
                            guild,
                            lobby_number=lobby_number,
                        ):
                            raise LookupError("Scrim registration message could not be refreshed.")
                    except (ScrimStorageError, LookupError, discord.Forbidden, discord.HTTPException):
                        logger.exception(
                            "Could not refresh scrim embeds after resetting guild %s lobby %s group %s.",
                            guild_id,
                            lobby_number,
                            group_number,
                        )
                        continue

                    previous_date = removed_dates.get(str(group_number))
                    removed_dates[str(group_number)] = occurrence_date
                    try:
                        self._save_scrims()
                    except ScrimStorageError:
                        if previous_date is None:
                            removed_dates.pop(str(group_number), None)
                        else:
                            removed_dates[str(group_number)] = previous_date
                        logger.exception(
                            "Could not save role-removal date for guild %s lobby %s group %s.",
                            guild_id,
                            lobby_number,
                            group_number,
                        )

    @remove_group_roles_after_deadline.before_loop
    async def before_remove_group_roles_after_deadline(self) -> None:
        await self.bot.wait_until_ready()

    def get_scrim(
        self,
        guild_id: int,
        lobby_number: int | None = None,
    ) -> dict[str, Any] | None:
        scrim = self.get_lobby(guild_id, lobby_number)
        if scrim is None:
            return None
        team_count = len(scrim["teams"])
        return {
            **scrim,
            "guild_id": guild_id,
            "team_count": team_count,
            "is_open": self._current_registration_status(scrim),
        }

    def get_registration_channel_id(
        self,
        guild_id: int,
        lobby_number: int | None = None,
    ) -> int | None:
        scrim = self.get_lobby(guild_id, lobby_number)
        channel_id = scrim.get("registration_channel_id") if scrim else None
        if not isinstance(channel_id, int):
            return None
        return channel_id

    def has_idp_admin_role(
        self,
        guild_id: int,
        lobby_number: int,
        member: discord.Member,
    ) -> bool:
        scrim = self.get_lobby(guild_id, lobby_number)
        role_id = scrim.get("idp_admin_role_id") if scrim else None
        return isinstance(role_id, int) and any(
            role.id == role_id for role in member.roles
        )

    async def ensure_idp_admin_role(self, guild: discord.Guild) -> discord.Role:
        role = discord.utils.get(guild.roles, name="idp-admin")
        if role is None:
            role = await guild.create_role(
                name="idp-admin",
                colour=discord.Color.red(),
                reason="Required for scrim punishment controls",
            )
        elif role.colour != discord.Color.red():
            await role.edit(
                colour=discord.Color.red(),
                reason="Set the scrim idp-admin role color",
            )
        return role

    def is_registration_banned(self, guild_id: int, member_id: int) -> bool:
        root = self.get_lobby(guild_id)
        if root is None:
            return False
        now = datetime.now(timezone.utc)
        bans = root.get("registration_bans", [])
        if not isinstance(bans, list):
            return False
        for ban in bans:
            if not isinstance(ban, dict) or ban.get("user_id") != member_id:
                continue
            try:
                expires_at = datetime.fromisoformat(ban["expires_at"])
            except (KeyError, TypeError, ValueError):
                logger.warning(
                    "Ignoring malformed scrim registration ban for guild %s.",
                    guild_id,
                )
                continue
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at > now:
                return True
        return False

    async def add_registration_ban(
        self,
        guild: discord.Guild,
        target: discord.Member,
        *,
        days: int,
        reason: str,
        moderator: discord.Member,
        lobby_number: int,
        group_number: int,
    ) -> None:
        root = self.get_lobby(guild.id)
        if root is None:
            raise LookupError("Scrim lobby is unavailable.")
        channel_id = root.get("scrim_ban_channel_id")
        channel = guild.get_channel(channel_id) if isinstance(channel_id, int) else None
        if not isinstance(channel, discord.TextChannel):
            channel = discord.utils.get(
                guild.text_channels,
                name="scrim ban",
            )
        if channel is None:
            channel = await guild.create_text_channel(
                "scrim ban",
                reason="Scrim registration ban log",
            )

        old_channel_id = root.get("scrim_ban_channel_id")
        root["scrim_ban_channel_id"] = channel.id
        try:
            self._save_scrims()
        except ScrimStorageError:
            if old_channel_id is None:
                root.pop("scrim_ban_channel_id", None)
            else:
                root["scrim_ban_channel_id"] = old_channel_id
            raise

        issued_at = datetime.now(timezone.utc)
        expires_at = issued_at + timedelta(days=days)
        embed = discord.Embed(
            title="Scrim Registration Ban",
            description=target.mention,
            color=discord.Color.red(),
            timestamp=issued_at,
        )
        embed.add_field(name="Days", value=str(days), inline=True)
        embed.add_field(name="Reason", value=reason, inline=False)
        embed.add_field(
            name="Expires",
            value=discord.utils.format_dt(expires_at, style="F"),
            inline=False,
        )
        embed.add_field(name="Moderator", value=moderator.mention, inline=False)
        embed.add_field(
            name="Scrim Group",
            value=f"Lobby {lobby_number} - Group {group_number}",
            inline=False,
        )
        message = await channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions(users=[target, moderator]),
        )
        previous_bans = copy.deepcopy(root.get("registration_bans", []))
        root.setdefault("registration_bans", []).append(
            {
                "user_id": target.id,
                "moderator_id": moderator.id,
                "reason": reason,
                "issued_at": issued_at.isoformat(),
                "expires_at": expires_at.isoformat(),
                "lobby_number": lobby_number,
                "group_number": group_number,
            }
        )
        try:
            self._save_scrims()
        except ScrimStorageError:
            root["registration_bans"] = previous_bans
            try:
                await message.delete()
            except (discord.Forbidden, discord.HTTPException):
                logger.exception("Could not roll back scrim ban log %s.", message.id)
            raise

    def is_registration_open(
        self,
        guild_id: int,
        lobby_number: int = 1,
        group_number: int | None = None,
    ) -> bool:
        scrim = self.get_lobby(guild_id, lobby_number)
        if not scrim or not scrim.get("setup_complete"):
            return False
        if not is_registration_window_open(scrim):
            return False
        if group_number is not None:
            return not self.are_group_slots_full(
                guild_id,
                lobby_number,
                group_number,
            )
        return self._current_registration_status(scrim)

    def are_slots_full(self, guild_id: int, lobby_number: int = 1) -> bool:
        scrim = self.get_lobby(guild_id, lobby_number)
        return bool(
            scrim
            and len(scrim["teams"]) >= scrim["slots"]
        )

    def are_group_slots_full(
        self,
        guild_id: int,
        lobby_number: int,
        group_number: int,
    ) -> bool:
        scrim = self.get_lobby(guild_id, lobby_number)
        if scrim is None:
            return True
        groups = get_scrim_groups(scrim)
        group = next(
            (
                entry for entry in groups
                if entry["group_number"] == group_number
            ),
            None,
        )
        if group is None and not groups and group_number == 1:
            group = {"slots": min(scrim["slots"], 12)}
        if (
            group is None
            or not isinstance(group.get("slots"), int)
            or group["slots"] < 1
        ):
            return True
        return self._group_is_full(scrim, group)

    def set_setup_value(
        self,
        guild_id: int,
        key: str,
        value: Any,
        *,
        lobby_number: int = 1,
    ) -> None:
        scrim = self.get_lobby(guild_id, lobby_number)
        if scrim is None:
            raise ValueError("Scrim setup no longer exists.")
        previous = copy.deepcopy(scrim)
        scrim[key] = value
        configured = scrim.setdefault("configured", [])
        if key not in configured:
            configured.append(key)
        try:
            self._save_scrims()
        except ScrimStorageError:
            self._replace_lobby(guild_id, lobby_number, previous)
            raise

    def set_setup_values(
        self,
        guild_id: int,
        values: dict[str, Any],
        *,
        lobby_number: int = 1,
    ) -> None:
        scrim = self.get_lobby(guild_id, lobby_number)
        if scrim is None:
            raise ValueError("Scrim setup no longer exists.")
        previous = copy.deepcopy(scrim)
        scrim.update(values)
        configured = scrim.setdefault("configured", [])
        for key in values:
            if key not in configured:
                configured.append(key)
        try:
            self._save_scrims()
        except ScrimStorageError:
            self._replace_lobby(guild_id, lobby_number, previous)
            raise

    def _replace_lobby(
        self,
        guild_id: int,
        lobby_number: int,
        scrim: dict[str, Any],
    ) -> None:
        root = self.scrims.get(str(guild_id))
        if root is None or root.get("lobby_number", 1) == lobby_number:
            self.scrims[str(guild_id)] = scrim
            return
        root.setdefault("additional_lobbies", {})[str(lobby_number)] = scrim

    def add_scrim_group(
        self,
        guild_id: int,
        group: dict[str, Any],
        *,
        lobby_number: int = 1,
    ) -> None:
        scrim = self.get_lobby(guild_id, lobby_number)
        if scrim is None:
            raise ValueError("This scrim lobby no longer exists.")
        groups = get_scrim_groups(scrim)
        if len(groups) >= MAX_GROUPS_PER_LOBBY:
            raise ValueError("A lobby can have at most 3 groups.")
        if any(existing["group_number"] == group["group_number"] for existing in groups):
            raise ValueError("That group number already exists in this lobby.")

        previous = copy.deepcopy(scrim)
        scrim["groups"] = [*groups, group]
        try:
            self._save_scrims()
        except ScrimStorageError:
            self._replace_lobby(guild_id, lobby_number, previous)
            raise

    async def publish_registration_if_ready(
        self,
        guild: discord.Guild,
        *,
        lobby_number: int = 1,
    ) -> None:
        scrim = self.get_lobby(guild.id, lobby_number)
        if scrim is None:
            raise LookupError("Scrim lobby is unavailable.")
        if not {
            "name",
            "slots",
            "assigned_role_id",
            "registration_channel_id",
            "slotlist_channel_id",
        }.issubset(scrim.get("configured", [])):
            return
        channel = guild.get_channel(scrim["registration_channel_id"])
        if not isinstance(channel, discord.TextChannel):
            raise LookupError("Registration channel is unavailable.")
        slotlist_channel = guild.get_channel(scrim["slotlist_channel_id"])
        if not isinstance(slotlist_channel, discord.TextChannel):
            raise LookupError("Slot-list channel is unavailable.")
        embed = make_scrim_embed(
            self.get_scrim(guild.id, lobby_number),
        )
        message_id = scrim.get("registration_message_id")
        if message_id:
            try:
                message = await channel.fetch_message(message_id)
                await message.edit(
                    embed=embed,
                    view=self.make_registration_view(guild.id, lobby_number),
                )
                scrim["setup_complete"] = True
                self._save_scrims()
                self._last_registration_status[
                    self._registration_key(guild.id, lobby_number)
                ] = self._current_registration_status(scrim)
                await self.refresh_slotlist_embed(
                    guild,
                    lobby_number=lobby_number,
                )
                return
            except discord.NotFound:
                pass
        message = await channel.send(
            embed=embed,
            view=self.make_registration_view(guild.id, lobby_number),
        )
        previous_complete = scrim.get("setup_complete", False)
        scrim["registration_message_id"] = message.id
        scrim["setup_complete"] = True
        try:
            self._save_scrims()
            self._last_registration_status[
                self._registration_key(guild.id, lobby_number)
            ] = self._current_registration_status(scrim)
        except ScrimStorageError:
            scrim["setup_complete"] = previous_complete
            try:
                await message.delete()
            except (discord.Forbidden, discord.HTTPException):
                pass
            raise
        await self.refresh_slotlist_embed(
            guild,
            lobby_number=lobby_number,
        )

    async def refresh_slotlist_embed(
        self,
        guild: discord.Guild,
        *,
        lobby_number: int = 1,
    ) -> None:
        scrim = self.get_lobby(guild.id, lobby_number)
        if scrim is None:
            raise LookupError("No scrim is configured in this server.")
        channel_id = scrim.get("slotlist_channel_id")
        channel = guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            raise LookupError("Scrim slot-list channel is unavailable.")

        embeds = make_slotlist_embeds(scrim)
        old_message_ids = scrim.get("slotlist_message_ids", [])
        if not isinstance(old_message_ids, list):
            old_message_ids = []
        new_message_ids: list[int] = []

        for index, (group_number, embed) in enumerate(embeds):
            view = PunishView(
                self,
                guild.id,
                lobby_number,
                group_number,
            )
            message: discord.Message | None = None
            if index < len(old_message_ids) and isinstance(old_message_ids[index], int):
                try:
                    message = await channel.fetch_message(old_message_ids[index])
                except discord.NotFound:
                    message = None
            if message is None:
                message = await channel.send(embed=embed, view=view)
            else:
                await message.edit(embed=embed, view=view)
            self.bot.add_view(view, message_id=message.id)
            new_message_ids.append(message.id)

        for message_id in old_message_ids[len(embeds):]:
            if not isinstance(message_id, int):
                continue
            try:
                old_message = await channel.fetch_message(message_id)
                await old_message.delete()
            except discord.NotFound:
                continue

        previous_ids = scrim.get("slotlist_message_ids")
        scrim["slotlist_message_ids"] = new_message_ids
        try:
            self._save_scrims()
        except ScrimStorageError:
            if previous_ids is None:
                scrim.pop("slotlist_message_ids", None)
            else:
                scrim["slotlist_message_ids"] = previous_ids
            raise

    async def publish_qualified_teams(
        self,
        guild: discord.Guild,
        moderator: discord.Member,
        *,
        lobby_number: int,
        group_number: int,
        team_ids: list[str],
        position: str,
        date_text: str,
    ) -> discord.TextChannel:
        scrim = self.get_lobby(guild.id, lobby_number)
        if scrim is None:
            raise LookupError("This scrim lobby is no longer available.")
        selected_ids = set(team_ids)
        teams = [
            team
            for team in scrim.get("teams", [])
            if isinstance(team, dict)
            and team.get("id") in selected_ids
            and team.get("group_number", 1) == group_number
            and isinstance(team.get("team_name"), str)
            and isinstance(team.get("captain_id"), int)
        ]
        if not teams or len(teams) != len(selected_ids):
            raise LookupError(
                "One or more selected teams are no longer registered in this group."
            )

        channel = discord.utils.get(guild.text_channels, name="scrims-qualify")
        if channel is None:
            channel = await guild.create_text_channel(
                "scrims-qualify",
                reason="Post scrim qualification results",
            )

        captain_mentions = " ".join(
            dict.fromkeys(f"<@{team['captain_id']}>" for team in teams)
        )
        team_lines = "\n".join(
            f"- **{discord.utils.escape_markdown(team['team_name'])}**"
            for team in teams
        )
        embed = discord.Embed(
            title="Congratulations!",
            description=(
                f"{captain_mentions}\n\n"
                f"**YOU QUALIFY FOR**\n"
                f"{discord.utils.escape_markdown(position)}\n\n"
                f"**QUALIFIED TEAMS**\n{team_lines}"
            ),
            color=discord.Color.gold(),
        )
        embed.add_field(
            name="🏆 LOBBY "
            f"{lobby_number} (GROUP {group_number}) - RESULTS",
            value="\u200b",
            inline=False,
        )
        embed.add_field(
            name="📅 DATE",
            value=date_text,
            inline=False,
        )
        embed.set_footer(
            text=f"Qualified by {moderator.display_name} (ID: {moderator.id})"
        )
        await channel.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions(
                users=True,
                roles=False,
                everyone=False,
            ),
        )
        return channel

    async def refresh_registration_embed(
        self,
        guild: discord.Guild,
        *,
        lobby_number: int = 1,
    ) -> bool:
        scrim = self.get_lobby(guild.id, lobby_number)
        if scrim is None:
            return False
        message_id = scrim.get("registration_message_id")
        channel_id = scrim.get("registration_channel_id")
        channel = guild.get_channel(channel_id) if isinstance(channel_id, int) else None
        if not message_id or not isinstance(channel, discord.TextChannel):
            return False
        try:
            message = await channel.fetch_message(message_id)
            await message.edit(
                embed=make_scrim_embed(self.get_scrim(guild.id, lobby_number)),
                view=self.make_registration_view(guild.id, lobby_number),
            )
            self._last_registration_status[
                self._registration_key(guild.id, lobby_number)
            ] = self._current_registration_status(scrim)
            return True
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            logger.warning(
                "Could not refresh scrim registration message %s in guild %s.",
                message_id,
                guild.id,
                exc_info=True,
            )
            return False

    def create_scrim(self, guild_id: int, scrim: dict[str, Any]) -> None:
        guild_key = str(guild_id)
        lobby_number = scrim.get("lobby_number")
        if not isinstance(lobby_number, int) or not 1 <= lobby_number <= 10:
            raise ValueError("Choose a lobby number from 1 to 10.")
        existing = self.get_lobby(guild_id, lobby_number)
        if existing is not None:
            raise ValueError(f"Lobby {lobby_number} already exists in this server.")
        previous = copy.deepcopy(self.scrims)
        if guild_key not in self.scrims:
            self.scrims[guild_key] = scrim
        else:
            root = self.scrims[guild_key]
            root.setdefault("additional_lobbies", {})[str(lobby_number)] = scrim
        try:
            self._save_scrims()
        except ScrimStorageError:
            self.scrims = previous
            raise

    async def ensure_existing_scrim_channels(
        self,
        guild: discord.Guild,
        *,
        lobby_number: int = 1,
    ) -> None:
        scrim = self.get_lobby(guild.id, lobby_number)
        if scrim is None:
            raise LookupError("Scrim lobby is unavailable.")
        registration_channel = guild.get_channel(scrim.get("registration_channel_id"))
        slotlist_channel = guild.get_channel(scrim.get("slotlist_channel_id"))
        if (
            not isinstance(registration_channel, discord.TextChannel)
            or not isinstance(slotlist_channel, discord.TextChannel)
        ):
            raise LookupError("Scrim registration or slot-list channel is unavailable.")

        previous = copy.deepcopy(scrim)
        try:
            configured = scrim.setdefault("configured", [])
            for key in ("name", "slots", "registration_channel_id", "slotlist_channel_id"):
                if key not in configured:
                    configured.append(key)
            if scrim.get("assigned_role_id") and "assigned_role_id" not in configured:
                configured.append("assigned_role_id")
            scrim["setup_complete"] = {
                "name",
                "slots",
                "assigned_role_id",
                "registration_channel_id",
                "slotlist_channel_id",
            }.issubset(configured)
            self._save_scrims()
        except ScrimStorageError:
            self._replace_lobby(guild.id, lobby_number, previous)
            raise

    async def create_scrim_channels(
        self,
        guild: discord.Guild,
        actor: discord.User | discord.Member,
        scrim: dict[str, Any],
    ) -> dict[str, Any]:
        registration_channel = guild.get_channel(scrim.get("registration_channel_id"))
        slotlist_channel = guild.get_channel(scrim.get("slotlist_channel_id"))
        if not isinstance(registration_channel, discord.TextChannel):
            raise LookupError("Choose a valid scrim registration text channel.")
        if not isinstance(slotlist_channel, discord.TextChannel):
            raise LookupError("Choose a valid scrim slot-list text channel.")

        saved_scrim = {
            **scrim,
            "registration_channel_id": registration_channel.id,
            "slotlist_channel_id": slotlist_channel.id,
            "setup_complete": True,
            "is_open": True,
            "teams": [],
        }
        self.create_scrim(guild.id, saved_scrim)
        return saved_scrim

    def reserve_team(
        self,
        guild_id: int,
        captain_id: int,
        name: str,
        member_ids: list[int],
        teammate_igns: str,
        email: str,
        *,
        lobby_number: int = 1,
        group_number: int = 1,
    ) -> str:
        scrim = self.get_lobby(guild_id, lobby_number)
        if scrim is None:
            raise ValueError("This scrim lobby is no longer available.")
        if self.are_group_slots_full(guild_id, lobby_number, group_number):
            raise ValueError(f"Group {group_number} slots have been filled.")
        if not self.is_registration_open(
            guild_id,
            lobby_number,
            group_number,
        ):
            raise ValueError(
                f"Registration for Group {group_number} is not open right now."
            )
        if (
            len(member_ids) not in {MAX_ROSTER_SIZE, MAX_ROSTER_SIZE - 1}
            or len(set(member_ids)) != len(member_ids)
            or captain_id not in member_ids
        ):
            raise ValueError(
                f"A team must have {MAX_ROSTER_SIZE} players, or {MAX_ROSTER_SIZE - 1} "
                f"when the captain is included in the teammate tags."
            )
        if any(
            self.is_registration_banned(guild_id, member_id)
            for member_id in member_ids
        ):
            raise ValueError("One or more players are banned from scrim registration.")
        normalized_name = name.casefold()
        if any(
            team["team_name"].casefold() == normalized_name
            and team.get("group_number", 1) == group_number
            for team in scrim["teams"]
        ):
            raise ValueError("That team name is already registered.")
        if any(
            member_id in team["member_ids"]
            for team in scrim["teams"]
            if team.get("group_number", 1) == group_number
            for member_id in member_ids
        ):
            raise ValueError("A teammate is already registered in another team.")

        team_id = uuid.uuid4().hex
        team = {
            "id": team_id,
            "captain_id": captain_id,
            "team_name": name,
            "member_ids": member_ids,
            "teammate_igns": teammate_igns,
            "email": email,
            "lobby_number": lobby_number,
            "group_number": group_number,
        }
        previous = copy.deepcopy(scrim)
        scrim["teams"].append(team)
        scrim["is_open"] = self._current_registration_status(scrim)
        try:
            self._save_scrims()
        except ScrimStorageError:
            self._replace_lobby(guild_id, lobby_number, previous)
            raise
        return team_id

    def find_member_team(
        self,
        guild_id: int,
        member_id: int,
        *,
        lobby_number: int | None = None,
        group_number: int | None = None,
    ) -> str | None:
        if lobby_number is None:
            lobbies = self.get_lobbies(guild_id)
        else:
            scrim = self.get_lobby(guild_id, lobby_number)
            lobbies = [scrim] if scrim is not None else []
        for scrim in lobbies:
            for team in scrim["teams"]:
                if (
                    group_number is not None
                    and team.get("group_number", 1) != group_number
                ):
                    continue
                if member_id in team["member_ids"]:
                    return team["team_name"]
        return None

    def get_user_teams(self, guild_id: int, user_id: int) -> list[tuple[int, dict[str, Any]]]:
        teams: list[tuple[int, dict[str, Any]]] = []
        for scrim in self.get_lobbies(guild_id):
            lobby_number = scrim.get("lobby_number", 1)
            group_numbers = sorted({
                team.get("group_number", 1)
                for team in scrim["teams"]
            })
            for group_number in group_numbers:
                group_teams = [
                    team
                    for team in scrim["teams"]
                    if team.get("group_number", 1) == group_number
                ]
                teams.extend(
                    (
                        slot_number,
                        {
                            **team,
                            "lobby_number": team.get("lobby_number", lobby_number),
                        },
                    )
                    for slot_number, team in enumerate(group_teams, start=1)
                    if team["captain_id"] == user_id
                )
        return teams

    def _find_team(self, guild_id: int, team_id: str) -> tuple[int, dict[str, Any], dict[str, Any]] | None:
        for scrim in self.get_lobbies(guild_id):
            lobby_number = scrim.get("lobby_number", 1)
            for team in scrim["teams"]:
                if team["id"] == team_id:
                    return lobby_number, scrim, team
        return None

    def rename_team(self, guild_id: int, team_id: str, name: str) -> None:
        found = self._find_team(guild_id, team_id)
        if found is None:
            raise ValueError("This server has not set up a scrim yet.")
        _, scrim, team = found
        if any(
            entry["id"] != team_id and entry["team_name"].casefold() == name.casefold()
            for entry in scrim["teams"]
        ):
            raise ValueError("That team name is already registered.")
        previous_name = team["team_name"]
        team["team_name"] = name
        try:
            self._save_scrims()
        except ScrimStorageError:
            team["team_name"] = previous_name
            raise

    async def respond_with_user_teams(
        self,
        interaction: discord.Interaction,
        *,
        changing_name: bool | None,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This button only works in a server.",
                ephemeral=True,
            )
            return
        scrim = self.get_lobby(interaction.guild.id)
        registration_channel_id = scrim.get("registration_channel_id") if scrim else None
        teams = self.get_user_teams(interaction.guild.id, interaction.user.id)
        if not teams:
            await interaction.response.send_message(
                embed=make_no_slot_embed(registration_channel_id),
                ephemeral=True,
            )
            return
        if changing_name is None:
            embed = discord.Embed(
                description="Here are your registered scrim slots.",
                color=discord.Color.blurple(),
            )
            embed.set_author(name="Scrims Slot Manager", url=SUPPORT_SERVER_URL)
            for slot_number, team in teams[:25]:
                embed.add_field(
                    name=discord.utils.escape_markdown(team["team_name"]),
                    value=(
                        f"**Lobby:** {team['lobby_number']}\n"
                        f"**Slot:** {slot_number}\n"
                        f"**Group:** {team.get('group_number', 1)}\n"
                        f"**Team members:**\n"
                        + "\n".join(
                            f"<@{member_id}>"
                            for member_id in team["member_ids"]
                        )
                    ),
                    inline=False,
                )
            await interaction.response.send_message(
                embed=embed,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        await interaction.response.send_message(
            "Select the slot you want to update.",
            view=UserTeamSelectView(
                self,
                interaction.user.id,
                interaction.guild.id,
                teams,
                changing_name=changing_name,
            ),
            ephemeral=True,
        )

    async def cancel_user_team(
        self,
        interaction: discord.Interaction,
        user_id: int,
        team_id: str,
    ) -> None:
        guild = interaction.guild
        if guild is None or interaction.user.id != user_id:
            await interaction.response.send_message(
                "This slot menu belongs to another user or server.",
                ephemeral=True,
            )
            return
        owned_team = next(
            (
                team
                for _, team in self.get_user_teams(guild.id, user_id)
                if team["id"] == team_id
            ),
            None,
        )
        if owned_team is None:
            await interaction.response.send_message(
                embed=make_no_slot_embed(self.get_registration_channel_id(guild.id)),
                ephemeral=True,
            )
            return
        lobby_number = owned_team.get("lobby_number", 1)

        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            self.delete_team(team_id)
        except ScrimStorageError:
            await interaction.followup.send(
                "I couldn't cancel your slot because the scrim data could not be saved.",
                ephemeral=True,
            )
            return

        warnings: list[str] = []

        scrim = self.get_lobby(guild.id, lobby_number)
        role_id = scrim.get("assigned_role_id") if scrim else None
        role_still_used = bool(
            role_id
            and any(
                lobby.get("assigned_role_id") == role_id
                and any(user_id in team["member_ids"] for team in lobby["teams"])
                for lobby in self.get_lobbies(guild.id)
            )
        )
        if role_id and not role_still_used:
            role = guild.get_role(role_id) if role_id else None
            if role is not None and isinstance(interaction.user, discord.Member):
                try:
                    await interaction.user.remove_roles(role, reason="Scrim slot cancelled")
                except (discord.Forbidden, discord.HTTPException):
                    warnings.append("I couldn't remove your scrim role.")

        try:
            registration_updated = await self.refresh_registration_embed(
                guild,
                lobby_number=lobby_number,
            )
            if not registration_updated:
                warnings.append("I couldn't refresh the registration embed.")
        except (ScrimStorageError, discord.Forbidden, discord.HTTPException):
            warnings.append("I couldn't refresh the registration message.")

        try:
            await self.refresh_slotlist_embed(guild, lobby_number=lobby_number)
        except (ScrimStorageError, discord.Forbidden, discord.HTTPException, LookupError):
            warnings.append("I couldn't refresh the scrim slot list.")

        response = "Your scrim slot was cancelled."
        if warnings:
            response += " " + " ".join(dict.fromkeys(warnings))
        await interaction.followup.send(response, ephemeral=True)

    async def change_user_team_name(
        self,
        interaction: discord.Interaction,
        user_id: int,
        team_id: str,
        new_name: str,
    ) -> None:
        guild = interaction.guild
        if guild is None or interaction.user.id != user_id:
            await interaction.response.send_message(
                "This team-name form belongs to another user or server.",
                ephemeral=True,
            )
            return
        owned_team = next(
            (
                team
                for _, team in self.get_user_teams(guild.id, user_id)
                if team["id"] == team_id
            ),
            None,
        )
        if owned_team is None:
            await interaction.response.send_message(
                embed=make_no_slot_embed(self.get_registration_channel_id(guild.id)),
                ephemeral=True,
            )
            return
        lobby_number = owned_team.get("lobby_number", 1)
        old_name = owned_team["team_name"]
        try:
            self.rename_team(guild.id, team_id, new_name)
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        except ScrimStorageError:
            await interaction.response.send_message(
                "I couldn't update your team name. Please try again later.",
                ephemeral=True,
            )
            return

        registration_warning = not await self.refresh_registration_embed(
            guild,
            lobby_number=lobby_number,
        )

        try:
            await self.refresh_slotlist_embed(guild, lobby_number=lobby_number)
        except (ScrimStorageError, discord.Forbidden, discord.HTTPException, LookupError):
            try:
                self.rename_team(guild.id, team_id, old_name)
            except (ValueError, ScrimStorageError):
                await interaction.response.send_message(
                    "I couldn't update the slot list or restore the previous team name. Contact a server manager.",
                    ephemeral=True,
                )
                return
            await interaction.response.send_message(
                "I couldn't update the slot list, so the team name was left unchanged.",
                ephemeral=True,
            )
            return

        response = f"Your team name was changed to **{discord.utils.escape_markdown(new_name)}**."
        if registration_warning:
            response += " I couldn't refresh the registration embed."
        await interaction.response.send_message(response, ephemeral=True)

    def delete_team(self, team_id: str) -> None:
        for guild_key in list(self.scrims):
            guild_id = int(guild_key)
            found = self._find_team(guild_id, team_id)
            if found is None:
                continue
            _, scrim, matching_team = found
            root_previous = copy.deepcopy(self.scrims[guild_key])
            scrim["teams"].remove(matching_team)
            scrim["is_open"] = len(scrim["teams"]) < scrim["slots"]
            try:
                self._save_scrims()
            except ScrimStorageError:
                self.scrims[guild_key] = root_previous
                raise
            return

    def set_registration_open(
        self,
        guild_id: int,
        is_open: bool,
        *,
        lobby_number: int = 1,
    ) -> bool:
        scrim = self.get_lobby(guild_id, lobby_number)
        if scrim is None:
            return False
        if is_open and len(scrim["teams"]) >= scrim["slots"]:
            return False
        if not is_open and len(scrim["teams"]) < scrim["slots"]:
            return False
        previous = scrim["is_open"]
        scrim["is_open"] = is_open
        try:
            self._save_scrims()
        except ScrimStorageError:
            scrim["is_open"] = previous
            raise
        return True

    def reset_scrim(self, guild_id: int) -> bool:
        guild_key = str(guild_id)
        scrim = self.scrims.pop(guild_key, None)
        if scrim is None:
            return False
        try:
            self._save_scrims()
        except ScrimStorageError:
            self.scrims[guild_key] = scrim
            raise
        return True

    async def manager_only(self, ctx: commands.Context) -> bool:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send("This command can only be used in a server.")
            return False
        if not has_scrims_permission(ctx.author):
            await ctx.send("You need Manage Server or Administrator permission for this command.")
            return False
        return True

    @discord.app_commands.command(name="ds", description="Open the Scrims Manager")
    @discord.app_commands.guild_only()
    async def ds_manager(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return
        if (
            not isinstance(interaction.user, discord.Member)
            or not has_scrims_permission(interaction.user)
        ):
            await interaction.response.send_message(
                "You need Manage Server or Administrator permission to manage scrims.",
                ephemeral=True,
            )
            return

        view = ScrimManagerView(self, interaction.guild)
        await interaction.response.send_message(
            embed=make_scrims_manager_embed(
                self.scrims.get(str(interaction.guild.id))
            ),
            view=view,
            ephemeral=True,
        )

    @commands.command(name="s")
    @commands.guild_only()
    async def ds_prefix(self, ctx: commands.Context) -> None:
        """Open the Scrims Manager with the Ds prefix command."""
        if not await self.manager_only(ctx) or ctx.guild is None:
            return
        view = ScrimManagerView(self, ctx.guild)
        await ctx.send(
            embed=make_scrims_manager_embed(self.scrims.get(str(ctx.guild.id))),
            view=view,
        )

    @commands.command(name="g")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def dg_manage_groups(self, ctx: commands.Context) -> None:
        """Let administrators select this server's scrim lobby and create groups."""
        if ctx.guild is None:
            return
        if not self.get_lobbies(ctx.guild.id):
            await ctx.send("There are no scrim lobbies in this server. Create a scrim first.")
            return
        await ctx.send(
            embed=discord.Embed(
                title="Select Scrim Lobby",
                description="Choose the lobby where you want to create a group.",
                color=discord.Color.blurple(),
            ),
            view=ScrimLobbyPickerView(self, ctx.guild),
        )

    @commands.hybrid_group(name="scrims", invoke_without_command=True)
    async def scrims(self, ctx: commands.Context) -> None:
        """Show this server's scrim status."""
        if ctx.guild is None:
            await ctx.send("Scrim commands can only be used in a server.")
            return
        scrim = self.get_scrim(ctx.guild.id)
        if scrim is None:
            await ctx.send("No scrim is configured. A manager can run `/scrims setup`.")
            return
        await ctx.send(embed=make_scrim_embed(scrim))

    @scrims.command(name="setup")
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def setup_scrim(
        self,
        ctx: commands.Context,
        lobby_number: int | None = None,
    ) -> None:
        """Open a lobby setup panel; create a new lobby when its number is unused."""
        if not await self.manager_only(ctx):
            return
        if ctx.guild is None:
            return
        guild = ctx.guild
        bot_member = guild.me
        if bot_member is None:
            await ctx.send("I couldn't resolve my server member. Please try again.")
            return

        if lobby_number is not None and not 1 <= lobby_number <= 10:
            await ctx.send("Lobby number must be from 1 to 10.")
            return
        scrim = (
            self.get_lobby(guild.id, lobby_number)
            if lobby_number is not None
            else self.get_lobby(guild.id)
        )
        if scrim is not None:
            setup_scrim = scrim
            setup_view = ScrimSetupView(self, guild, setup_scrim)
        else:
            setup_scrim = {
                "name": "Scrim",
                "slots": 16,
                "assigned_role_id": None,
                "configured": [],
            }
            if lobby_number is not None:
                setup_scrim["lobby_number"] = lobby_number
                setup_scrim["configured"].append("lobby_number")
            setup_view = ScrimSetupView(
                self,
                guild,
                setup_scrim,
                is_new=True,
            )

        setup_message = await ctx.send(
            embed=make_setup_embed(setup_view.scrim),
            view=setup_view,
        )
        setup_view.message = setup_message
        if setup_view.is_new:
            await ctx.send(
                "Setup panel ready. Configure the lobby number, role, slots, scrim name, "
                "registration channel, and slot-list channel, then click Save Scrim."
            )
        else:
            registration_channel_id = scrim.get("registration_channel_id")
            registration_channel = (
                guild.get_channel(registration_channel_id)
                if isinstance(registration_channel_id, int)
                else None
            )
            slotlist_channel = guild.get_channel(scrim.get("slotlist_channel_id"))
            if isinstance(registration_channel, discord.TextChannel) and isinstance(
                slotlist_channel,
                discord.TextChannel,
            ):
                await ctx.send(
                    f"Setup panel ready. Registration: {registration_channel.mention}; "
                    f"slot list: {slotlist_channel.mention}. Update settings, then click Save Scrim."
                )
            else:
                await ctx.send("Setup panel ready. Set both channels, then click Save Scrim.")

    @scrims.command(name="registrations", aliases=["list"])
    async def list_registrations(self, ctx: commands.Context) -> None:
        """Show registered teams."""
        if ctx.guild is None:
            await ctx.send("This command can only be used in a server.")
            return
        lobbies = self.get_lobbies(ctx.guild.id)
        if not lobbies:
            await ctx.send("Set up a scrim first with `/scrims setup`.")
            return
        teams = [
            (lobby.get("lobby_number", 1), slot_number, team)
            for lobby in lobbies
            for slot_number, team in enumerate(lobby["teams"], start=1)
        ]
        if not teams:
            await ctx.send("There are no team registrations yet.")
            return
        lines = []
        for lobby_number, slot_number, team in teams:
            roster = team["member_ids"]
            lines.append(
                f"**Lobby {lobby_number}, Slot {slot_number}: "
                f"{discord.utils.escape_markdown(team['team_name'])}** "
                f"| Captain: <@{team['captain_id']}> | Players: {len(roster)}"
            )
        for start in range(0, len(lines), 20):
            embed = discord.Embed(
                title="Scrim registrations",
                description="\n".join(lines[start : start + 20]),
                color=discord.Color.blurple(),
            )
            await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @scrims.command(name="close")
    async def close_registrations(self, ctx: commands.Context) -> None:
        """Close scrim registrations."""
        if not await self.manager_only(ctx) or ctx.guild is None:
            return
        try:
            updated = self.set_registration_open(ctx.guild.id, False)
        except ScrimStorageError:
            await ctx.send("I couldn't save this change locally. Please try again later.")
            return
        if not updated:
            scrim = self.scrims.get(str(ctx.guild.id))
            if scrim is None:
                await ctx.send("Set up a scrim first with `/scrims setup`.")
            else:
                await ctx.send(
                    "Registrations cannot be closed until all scrim slots are full."
                )
            return
        await ctx.send("Scrim slots are full. Registrations are closed.")

    @scrims.command(name="open")
    async def open_registrations(self, ctx: commands.Context) -> None:
        """Open scrim registrations."""
        if not await self.manager_only(ctx) or ctx.guild is None:
            return
        try:
            updated = self.set_registration_open(ctx.guild.id, True)
        except ScrimStorageError:
            await ctx.send("I couldn't save this change locally. Please try again later.")
            return
        if not updated:
            scrim = self.scrims.get(str(ctx.guild.id))
            if scrim is None:
                await ctx.send("Set up a scrim first with `/scrims setup`.")
            else:
                await ctx.send("All scrim slots are full; registrations cannot be reopened.")
            return
        await ctx.send("Scrim registrations are open again.")

    @scrims.command(name="reset")
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def reset_scrim_command(self, ctx: commands.Context) -> None:
        """Remove scrim configuration and registrations without deleting configured channels."""
        if not await self.manager_only(ctx) or ctx.guild is None:
            return
        scrim = self.scrims.get(str(ctx.guild.id))
        if scrim is None:
            await ctx.send("There is no scrim configured in this server.")
            return

        try:
            removed = self.reset_scrim(ctx.guild.id)
        except ScrimStorageError:
            await ctx.send("I couldn't remove scrim data from local storage. Please try again later.")
            return
        if not removed:
            await ctx.send("There is no scrim configured in this server.")
            return
        await ctx.send("Scrim configuration and registrations were removed. Configured channels were left untouched.")

    async def cog_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("You need Manage Server or Administrator permission for this command.")
        elif isinstance(error, commands.BotMissingPermissions):
            await ctx.send("I need Manage Channels permission to set up a scrim.")
        elif isinstance(error, commands.NoPrivateMessage):
            await ctx.send("This command can only be used in a server.")
        else:
            raise error

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: discord.app_commands.AppCommandError,
    ) -> None:
        if isinstance(error, discord.app_commands.MissingPermissions):
            message = "You need Manage Server or Administrator permission for this command."
        elif isinstance(error, discord.app_commands.BotMissingPermissions):
            message = "I need Manage Channels permission to set up a scrim."
        else:
            raise error
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Scrims(bot))