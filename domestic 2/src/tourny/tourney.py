from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

import discord
from discord.ext import commands

MENTION_PATTERN = re.compile(r"<@!?(\d+)>")
MAX_ROSTER_SIZE = 5
TEAMMATE_COUNT = 4
GROUP_SIZE = 12
GMAIL_PATTERN = re.compile(r"^[^@\s]+@gmail\.com$", re.IGNORECASE)
STORE_PATH = Path(__file__).resolve().parents[2] / "data" / "tournaments.json"
SUPPORT_SERVER_URL = "https://discord.gg/trAjccpNq3"
logger = logging.getLogger(__name__)


class TournamentStorageError(RuntimeError):
    pass


async def _delete_message_after_delay(message: discord.Message) -> None:
    await asyncio.sleep(5)
    try:
        await message.delete()
    except discord.NotFound:
        pass
    except (discord.Forbidden, discord.HTTPException):
        logger.warning("Could not delete temporary tournament message %s.", message.id)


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


def has_tourney_permission(member: discord.Member) -> bool:
    permissions = member.guild_permissions
    return permissions.administrator or permissions.manage_guild


def make_tournament_embed(
    tournament: dict[str, Any],
    *,
    title: str | None = None,
    description: str | None = None,
) -> discord.Embed:
    slots = tournament["slots"]
    team_count = tournament["team_count"]
    slots_remaining = max(slots - team_count, 0)
    progress = min(team_count / slots, 1) if slots else 0
    filled_blocks = round(progress * 10)
    progress_bar = f"[{'█' * filled_blocks}{'░' * (10 - filled_blocks)}]"
    is_open = tournament["is_open"]

    embed = discord.Embed(
        title=title or tournament["name"],
        description=description or (
            "**The tournament is live!**\n\n"
            "Register your team below."
        ),
        color=discord.Color.green() if is_open else discord.Color.red(),
    )
    embed.add_field(
        name="Team Slots",
        value=f"**{team_count:,}** / **{slots:,}** teams",
        inline=False,
    )
    embed.add_field(
        name="Slots Left",
        value=f"**{slots_remaining:,}**",
        inline=False,
    )
    embed.add_field(
        name="Registration",
        value="**OPEN**" if is_open else "**CLOSED**",
        inline=False,
    )
    embed.add_field(
        name="Tournament Progress",
        value=f"{progress_bar}  **{progress:.0%}** full",
        inline=False,
    )
    embed.set_footer(text="Made By Livyyyy")
    return embed


def make_setup_embed(tournament: dict[str, Any]) -> discord.Embed:
    role_id = tournament.get("assigned_role_id")
    embed = discord.Embed(title="Tournament Setup", color=discord.Color.blurple())
    embed.add_field(
        name="1️⃣ Assigned role",
        value=f"<@&{role_id}> (`{role_id}`)" if role_id else "Not set",
        inline=False,
    )
    embed.add_field(
        name="2️⃣ Slots",
        value=str(tournament["slots"]) if "slots" in tournament.get("configured", []) else "Not set",
        inline=False,
    )
    embed.add_field(
        name="3️⃣ Tournament Name",
        value=tournament["name"] if "name" in tournament.get("configured", []) else "Not set",
        inline=False,
    )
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
    embed.set_author(name="Tourney Slot Manager -", url="https://discord.gg/trAjccpNq3")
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
    embed.set_author(name="Tourney Slot Manager", url=SUPPORT_SERVER_URL)
    return embed


def make_confirmation_embed(team: dict[str, Any], slot_number: int) -> discord.Embed:
    embed = discord.Embed(title=team["team_name"], color=discord.Color.blurple())
    embed.add_field(name="Slot", value=str(slot_number), inline=False)
    embed.add_field(name="Captain", value=f"<@{team['captain_id']}>", inline=False)
    embed.add_field(
        name="Teammates",
        value=" ".join(f"<@{member_id}>" for member_id in team["member_ids"][1:]),
        inline=False,
    )
    embed.add_field(
        name="Teammates' in-game names",
        value=team["teammate_igns"],
        inline=False,
    )
    embed.add_field(name="Gmail", value=team["email"], inline=False)
    return embed


class TeamRegistrationModal(discord.ui.Modal, title="Tournament Registration"):
    team_name = discord.ui.TextInput(
        label="Team name",
        placeholder="Enter your team name",
        max_length=80,
    )
    email = discord.ui.TextInput(
        label="Enter your Gmail",
        placeholder="Enter your valid gmail",
        max_length=254,
        required=True,
    )
    teammate_igns = discord.ui.TextInput(
        label="Teammates' in-game names",
        placeholder="Enter four teammate IGN per line (4 total)",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=400,
    )

    def __init__(self, cog: Tourney, guild: discord.Guild, user_id: int):
        super().__init__(timeout=120)
        self.cog = cog
        self.guild = guild
        self.user_id = user_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.user, discord.Member):
            await _send_temporary_interaction_message(interaction, "Use this form in the server.")
            return

        name = self.team_name.value.strip()
        if not name:
            await _send_temporary_interaction_message(interaction, "Team name cannot be empty.")
            return

        email = self.email.value.strip()
        if not GMAIL_PATTERN.fullmatch(email):
            await _send_temporary_interaction_message(interaction, "Enter your valid gmail.")
            return

        if self.cog.find_member_team(self.guild.id, interaction.user.id) is not None:
            await _send_temporary_interaction_message(
                interaction,
                "You're already registered for this tournament.",
            )
            return

        teammate_igns = self.teammate_igns.value.strip()
        ign_entries = [entry.strip() for entry in teammate_igns.splitlines() if entry.strip()]
        if len(ign_entries) != TEAMMATE_COUNT:
            await _send_temporary_interaction_message(
                interaction,
                f"Enter exactly {TEAMMATE_COUNT} teammates' in-game names, one per line.",
            )
            return
        teammate_igns = "\n".join(ign_entries)

        channel_id = self.cog.get_registration_channel_id(self.guild.id)
        channel = self.guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            await _send_temporary_interaction_message(
                interaction,
                "The registration channel is missing. Ask a server manager to run `/tourney setup` again.",
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        prompt_message = await channel.send(
            f"{interaction.user.mention}, send exactly {TEAMMATE_COUNT} teammate Discord tags in one message. "
            "This request expires in 2 minutes.",
            allowed_mentions=discord.AllowedMentions(users=[interaction.user]),
        )
        try:
            message = await self.cog.bot.wait_for(
                "message",
                timeout=120,
                check=lambda candidate: (
                    candidate.author.id == interaction.user.id
                    and candidate.channel.id == channel.id
                    and candidate.guild is not None
                    and candidate.guild.id == self.guild.id
                ),
            )
        except TimeoutError:
            await _send_temporary_interaction_message(interaction, "Times Up")
            return

        _schedule_message_deletion(prompt_message)
        _schedule_message_deletion(message)

        mentioned_ids = [int(value) for value in MENTION_PATTERN.findall(message.content)]
        if len(mentioned_ids) != TEAMMATE_COUNT or len(set(mentioned_ids)) != TEAMMATE_COUNT:
            await _send_temporary_interaction_message(
                interaction,
                f"Registration cancelled: send exactly {TEAMMATE_COUNT} different teammate tags in one message.",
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
                    "Registration cancelled: all four tags must belong to current server members.",
                )
                return
            if member_id != interaction.user.id:
                member_ids.append(member_id)

        duplicate = next(
            (
                (member_id, team_name)
                for member_id in member_ids
                if (team_name := self.cog.find_member_team(self.guild.id, member_id)) is not None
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

        confirm_channel_id = self.cog.get_confirm_channel_id(self.guild.id)
        confirm_channel = self.guild.get_channel(confirm_channel_id) if confirm_channel_id else None
        if not isinstance(confirm_channel, discord.TextChannel):
            await _send_temporary_interaction_message(
                interaction,
                "The confirm-team channel is missing. Ask a manager to reset setup.",
            )
            return

        try:
            team_id = self.cog.reserve_team(
                self.guild.id,
                interaction.user.id,
                name,
                member_ids,
                teammate_igns,
                email,
            )
        except ValueError as error:
            await _send_temporary_interaction_message(interaction, str(error))
            return
        except TournamentStorageError:
            await _send_temporary_interaction_message(
                interaction,
                "I couldn't save this registration locally. Please try again later.",
            )
            return

        tournament = self.cog.tournaments[str(self.guild.id)]
        role_id = tournament.get("assigned_role_id")
        role = self.guild.get_role(role_id) if role_id else None
        role_added = False
        try:
            if role is None:
                raise ValueError("The assigned tournament role no longer exists.")
            await interaction.user.add_roles(role, reason=f"Registered for {tournament['name']}")
            role_added = True
        except (discord.Forbidden, discord.HTTPException, ValueError):
            try:
                self.cog.delete_team(team_id)
            except TournamentStorageError:
                pass
            await _send_temporary_interaction_message(
                interaction,
                "I couldn't assign the tournament role. Check my role position and permissions, then try again.",
            )
            return

        tournament = self.cog.tournaments[str(self.guild.id)]
        team = next(team for team in tournament["teams"] if team["id"] == team_id)
        confirmation_message: discord.Message | None = None
        try:
            confirmation_message = await confirm_channel.send(
                embed=make_confirmation_embed(team, len(tournament["teams"])),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            team["confirm_message_id"] = confirmation_message.id
            try:
                self.cog._save_tournaments()
            except TournamentStorageError:
                team.pop("confirm_message_id", None)
                raise
        except (discord.Forbidden, discord.HTTPException, TournamentStorageError):
            if confirmation_message is not None:
                try:
                    await confirmation_message.delete()
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    logger.warning(
                        "Could not remove incomplete confirmation message %s.",
                        confirmation_message.id,
                    )
            try:
                self.cog.delete_team(team_id)
            except TournamentStorageError as error:
                logger.error("Could not roll back team %s after confirmation failed: %s", team_id, error)
            if role_added:
                try:
                    await interaction.user.remove_roles(role, reason="Tournament registration did not complete")
                except (discord.Forbidden, discord.HTTPException):
                    logger.warning("Could not remove the tournament role after registration rollback.")
            await _send_temporary_interaction_message(
                interaction,
                "I couldn't post the confirmation. Check my channel permissions and try again.",
            )
            return

        await self.cog.refresh_registration_embed(self.guild)
        tournament = self.cog.tournaments[str(self.guild.id)]
        slots_full = len(tournament["teams"]) >= tournament["slots"]
        if slots_full:
            await channel.send(
                f"🏁 {tournament['name']} slots are full. Registrations are now closed."
            )
        await _send_temporary_interaction_message(interaction, f"Team **{name}** registered.")

    async def on_timeout(self) -> None:
        channel_id = self.cog.get_registration_channel_id(self.guild.id)
        channel = self.guild.get_channel(channel_id) if channel_id else None
        if isinstance(channel, discord.TextChannel):
            timeout_message = await channel.send(
                f"<@{self.user_id}> Times Up.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            _schedule_message_deletion(timeout_message)


class RegistrationView(discord.ui.View):
    def __init__(self, cog: Tourney, *, namespace: str | None = None):
        super().__init__(timeout=None)
        self.cog = cog
        if namespace is not None:
            self.children[0].custom_id = f"{namespace}:register"

    @discord.ui.button(
        label="Register Team",
        style=discord.ButtonStyle.success,
        custom_id="tourney:register",
    )
    async def register_team(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if interaction.guild is None:
            await _send_temporary_interaction_message(
                interaction,
                "This button only works in a server.",
            )
            return
        if self.cog.are_slots_full(interaction.guild.id):
            await _send_temporary_interaction_message(
                interaction,
                "Tournament slots are full. Registration is closed.",
            )
            return
        if self.cog.find_member_team(interaction.guild.id, interaction.user.id) is not None:
            already_registered = discord.Embed(
                description=f"{interaction.user.mention} You're already registered.",
                color=discord.Color.red(),
            )
            await _send_temporary_interaction_message(
                interaction,
                embed=already_registered,
                allowed_mentions=discord.AllowedMentions(users=[interaction.user]),
            )
            return
        if not self.cog.is_registration_open(interaction.guild.id):
            await _send_temporary_interaction_message(
                interaction,
                "Tournament registration is not available right now.",
            )
            return
        await interaction.response.send_modal(
            TeamRegistrationModal(self.cog, interaction.guild, interaction.user.id)
        )


class SlotsModal(discord.ui.Modal, title="Set Tournament Slots"):
    slots_input = discord.ui.TextInput(
        label="Maximum slots (2-2000)",
        placeholder="Enter a number from 2 to 2000",
        min_length=1,
        max_length=4,
    )

    def __init__(self, panel: TournamentSetupView):
        super().__init__(timeout=180)
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        value = self.slots_input.value.strip()
        if not value.isdecimal() or not 2 <= int(value) <= 2000:
            await interaction.response.send_message("Slots must be a number from 2 to 2000.", ephemeral=True)
            return
        await self.panel.set_value(interaction, "slots", int(value))


class TournamentNameModal(discord.ui.Modal, title="Set Tournament Name"):
    name_input = discord.ui.TextInput(
        label="Tournament name",
        placeholder="Enter the tournament name",
        max_length=100,
    )

    def __init__(self, panel: TournamentSetupView):
        super().__init__(timeout=180)
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        name = self.name_input.value.strip()
        if not name:
            await interaction.response.send_message("Tournament name cannot be empty.", ephemeral=True)
            return
        await self.panel.set_value(interaction, "name", name)


class TournamentRolePicker(discord.ui.View):
    def __init__(self, panel: TournamentSetupView):
        super().__init__(timeout=120)
        self.panel = panel
        self.add_item(discord.ui.RoleSelect(placeholder="Choose the role given after registration"))
        self.children[0].callback = self.select_role

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member) or not has_tourney_permission(interaction.user):
            await interaction.response.send_message("Only server managers can change tournament setup.", ephemeral=True)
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
    def __init__(self, setup_view: TournamentSetupView):
        super().__init__(timeout=300)
        self.setup_view = setup_view
        self.cog = setup_view.cog
        self.guild = setup_view.guild

    def make_embed(self) -> discord.Embed:
        tournament = self.setup_view.tournament
        channel_id = tournament.get("group_channel_id")
        channel = self.guild.get_channel(channel_id) if channel_id else None
        channel_display = (
            f"{channel.mention} (`{channel.id}`)"
            if isinstance(channel, discord.TextChannel)
            else (f"<#{channel_id}> (`{channel_id}`)" if channel_id else "Not set")
        )
        embed = discord.Embed(
            title="Tourney Group Management",
            description="Use group list to post group/slotlist in channel.",
            color=discord.Color.blurple(),
        )
        embed.add_field(
            name="🇦 Ping Role @everyone",
            value="Yes" if tournament.get("group_ping_everyone", False) else "No",
            inline=False,
        )
        embed.add_field(name="Channel", value=channel_display, inline=False)
        return embed

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.guild_id != self.guild.id
            or not isinstance(interaction.user, discord.Member)
            or not has_tourney_permission(interaction.user)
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
            self.setup_view.tournament[key] = value
        else:
            try:
                self.cog.set_setup_value(self.guild.id, key, value)
                self.setup_view.tournament = copy.deepcopy(
                    self.cog.tournaments[str(self.guild.id)]
                )
            except TournamentStorageError:
                await interaction.response.send_message(
                    "I couldn't save this group setting. Please try again.",
                    ephemeral=True,
                )
                return

        setup_panel_warning: str | None = None
        if self.setup_view.message is not None:
            try:
                await self.setup_view.message.edit(
                    embed=make_setup_embed(self.setup_view.tournament),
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
        currently_enabled = self.setup_view.tournament.get(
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
        tournament = self.cog.tournaments.get(str(self.guild.id))
        if tournament is None or len(tournament["teams"]) < tournament["slots"]:
            await interaction.response.send_message(
                "Your tourney slots are not full, please do not use this button at this time.",
                ephemeral=True,
            )
            return

        channel_id = self.setup_view.tournament.get("group_channel_id")
        channel = self.guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                "Set a valid text channel before sending the group list.",
                ephemeral=True,
            )
            return

        embeds = make_group_embeds(tournament["teams"])
        if not embeds:
            await interaction.response.send_message(
                "There are no registered teams to post.",
                ephemeral=True,
            )
            return

        ping_everyone = self.setup_view.tournament.get(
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


class TournamentSetupView(discord.ui.View):
    def __init__(
        self,
        cog: Tourney,
        guild: discord.Guild,
        tournament: dict[str, Any],
        *,
        is_new: bool = False,
    ):
        super().__init__(timeout=900)
        self.cog = cog
        self.guild = guild
        self.tournament = copy.deepcopy(tournament)
        self.is_new = is_new
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member) or not has_tourney_permission(interaction.user):
            await interaction.response.send_message(
                f"{interaction.user.mention} You need Manage Server or Administrator permission.",
                ephemeral=True,
            )
            return False
        return True

    async def set_value(self, interaction: discord.Interaction, key: str, value: Any) -> None:
        if self.is_new:
            self.tournament[key] = value
            configured = self.tournament.setdefault("configured", [])
            if key not in configured:
                configured.append(key)
        else:
            try:
                self.cog.set_setup_value(self.guild.id, key, value)
                self.tournament = copy.deepcopy(self.cog.tournaments[str(self.guild.id)])
            except TournamentStorageError:
                await interaction.response.send_message(
                    "I couldn't save this setting locally. Please try again.",
                    ephemeral=True,
                )
                return

        if self.message is not None:
            await self.message.edit(embed=make_setup_embed(self.tournament), view=self)
        await interaction.response.send_message("Tournament setup updated.", ephemeral=True)

    @discord.ui.button(label="Assigned role", emoji="1️⃣", style=discord.ButtonStyle.primary)
    async def set_role(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_message(
            "Select the role to give registered captains.",
            view=TournamentRolePicker(self),
            ephemeral=True,
        )

    @discord.ui.button(label="Slots", emoji="2️⃣", style=discord.ButtonStyle.primary)
    async def set_slots(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(SlotsModal(self))

    @discord.ui.button(label="Tournament Name", emoji="3️⃣", style=discord.ButtonStyle.primary)
    async def set_name(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(TournamentNameModal(self))

    @discord.ui.button(label="Manage Group", style=discord.ButtonStyle.primary, row=1)
    async def manage_group(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        tournament = self.cog.tournaments.get(str(self.guild.id))
        if tournament is None or len(tournament["teams"]) < tournament["slots"]:
            await interaction.response.send_message(
                "Your tourney slots are not full, please do not use this button at this time.",
                ephemeral=True,
            )
            return
        group_view = GroupManagementView(self)
        await interaction.response.send_message(
            embed=group_view.make_embed(),
            view=group_view,
            ephemeral=True,
        )

    @discord.ui.button(label="Save Tournament", style=discord.ButtonStyle.success, row=2)
    async def save_tournament(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.is_new and str(self.guild.id) in self.cog.tournaments:
            await interaction.response.send_message(
                embed=make_tournament_limit_embed(),
                view=PremiumPurchaseView(),
                ephemeral=True,
            )
            return
        bot_member = self.guild.me
        if bot_member is None:
            await interaction.response.send_message(
                "I couldn't resolve my server member. Please try again.",
                ephemeral=True,
            )
            return
        bot_permissions = bot_member.guild_permissions
        missing_permissions = [
            permission
            for permission in ("manage_channels", "manage_roles")
            if not getattr(bot_permissions, permission)
        ]
        if missing_permissions:
            permission_names = " and ".join(
                permission.replace("_", " ").title()
                for permission in missing_permissions
            )
            await interaction.response.send_message(
                f"I need the {permission_names} server permission to create tournament channels and set their access.",
                ephemeral=True,
            )
            return
        if not {"name", "slots", "assigned_role_id"}.issubset(self.tournament.get("configured", [])):
            await interaction.response.send_message(
                "Set the assigned role, slots, and tournament name before saving.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if self.is_new:
                self.tournament = await self.cog.create_tournament_channels(
                    self.guild,
                    interaction.user,
                    self.tournament,
                )
                self.is_new = False
            else:
                await self.cog.ensure_existing_tournament_channels(self.guild)
                self.tournament = copy.deepcopy(self.cog.tournaments[str(self.guild.id)])
            await self.cog.publish_registration_if_ready(self.guild)
        except ValueError as error:
            if str(self.guild.id) in self.cog.tournaments:
                await interaction.followup.send(
                    embed=make_tournament_limit_embed(),
                    view=PremiumPurchaseView(),
                    ephemeral=True,
                )
                return
            logger.exception("Tournament setup failed with invalid data: %s", error)
            await interaction.followup.send(
                "Tournament details could not be saved. Check the tournament settings and try again.",
                ephemeral=True,
            )
            return
        except TournamentStorageError:
            logger.exception("Tournament setup failed while saving local data.")
            await interaction.followup.send(
                "I couldn't save the tournament data locally. Please try again later.",
                ephemeral=True,
            )
            return
        except discord.Forbidden:
            logger.exception("Discord denied a tournament setup operation.")
            await interaction.followup.send(
                "Discord denied access while setting up the tournament. Check my Manage Channels and Manage Roles permissions.",
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            logger.exception("Discord API failed during tournament setup.")
            await interaction.followup.send(
                "Discord couldn't complete the tournament setup. Please try again.",
                ephemeral=True,
            )
            return
        except LookupError:
            logger.exception("Tournament setup could not resolve a required channel.")
            await interaction.followup.send(
                "A required tournament channel is unavailable. Run `/tourney reset` and set up the tournament again.",
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            "Tournament saved and registration published.",
            ephemeral=True,
        )


def make_tournament_limit_embed() -> discord.Embed:
    return discord.Embed(
        title="Tournament limit reached",
        description=(
            "Create only 1 tourney. If you need a 2nd tournament, "
            "you need Bot Premium."
        ),
        color=discord.Color.red(),
    )


class PremiumPurchaseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=300)
        self.add_item(
            discord.ui.Button(
                label="Purchase Premium",
                style=discord.ButtonStyle.link,
                url="https://discord.gg/trAjccpNq3",
            )
        )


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
            placeholder="Select the Tourney Slot channel",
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
    def __init__(self, cog: Tourney, author_id: int, guild_id: int):
        super().__init__(timeout=300)
        self.cog = cog
        self.author_id = author_id
        self.guild_id = guild_id
        self.selected_channel: discord.TextChannel | None = None
        self.message: discord.InteractionMessage | None = None

    def make_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="Tourney Slot Manager",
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
            "Select the channel for the Tourney Slot embed.",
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
                view=TourneySlotView(self.cog),
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "I don't have permission to send embeds in that channel.",
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            await interaction.response.send_message(
                "The Tourney Slot embed could not be sent. Please try again.",
                ephemeral=True,
            )
            return

        await interaction.response.edit_message(
            content=f"Tourney Slot embed sent to {self.selected_channel.mention}.",
            embed=None,
            view=None,
        )


class UserTeamSelectView(discord.ui.View):
    def __init__(
        self,
        cog: Tourney,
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
                label=f"Slot {slot_number} - {team['team_name']}"[:100],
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

    def __init__(self, cog: Tourney, user_id: int, guild_id: int, team_id: str):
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


class TourneySlotView(discord.ui.View):
    def __init__(self, cog: Tourney, *, namespace: str | None = None):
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
        custom_id="tourney_slot:cancel",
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
        custom_id="tourney_slot:details",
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
        custom_id="tourney_slot:rename",
    )
    async def change_team_name(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        await self.cog.respond_with_user_teams(interaction, changing_name=True)


class Tourney(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.store_path = STORE_PATH
        self.tournaments = self._load_tournaments()

    def _load_tournaments(self) -> dict[str, dict[str, Any]]:
        if not self.store_path.exists():
            return {}
        try:
            payload = json.loads(self.store_path.read_text(encoding="utf-8"))
            tournaments = payload["tournaments"]
            if not isinstance(tournaments, dict):
                raise ValueError("The tournaments entry must be an object.")
            return tournaments
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
            raise TournamentStorageError(
                f"Could not read tournament data from {self.store_path}."
            ) from error

    def _save_tournaments(self) -> None:
        temporary_path: Path | None = None
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.store_path.parent,
                prefix="tournaments-",
                suffix=".tmp",
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                json.dump(
                    {"version": 1, "tournaments": self.tournaments},
                    temporary_file,
                    ensure_ascii=False,
                    indent=2,
                )
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            os.replace(temporary_path, self.store_path)
        except OSError as error:
            raise TournamentStorageError("Could not save local tournament data.") from error
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink(missing_ok=True)

    async def cog_load(self) -> None:
        self.bot.add_view(self.make_registration_view())
        self.bot.add_view(TourneySlotView(self))

    def make_registration_view(self) -> RegistrationView:
        return RegistrationView(self)

    def get_tournament(self, guild_id: int) -> dict[str, Any] | None:
        tournament = self.tournaments.get(str(guild_id))
        if tournament is None:
            return None
        team_count = len(tournament["teams"])
        return {
            **tournament,
            "guild_id": guild_id,
            "team_count": team_count,
            "is_open": team_count < tournament["slots"],
        }

    def get_registration_channel_id(self, guild_id: int) -> int | None:
        tournament = self.tournaments.get(str(guild_id))
        if tournament is None:
            return None
        return int(tournament["registration_channel_id"])

    def get_confirm_channel_id(self, guild_id: int) -> int | None:
        tournament = self.tournaments.get(str(guild_id))
        if tournament is None or "confirm_channel_id" not in tournament:
            return None
        return int(tournament["confirm_channel_id"])

    def is_registration_open(self, guild_id: int) -> bool:
        tournament = self.tournaments.get(str(guild_id))
        return bool(
            tournament
            and len(tournament["teams"]) < tournament["slots"]
            and tournament.get("setup_complete")
        )

    def are_slots_full(self, guild_id: int) -> bool:
        tournament = self.tournaments.get(str(guild_id))
        return bool(
            tournament
            and len(tournament["teams"]) >= tournament["slots"]
        )

    def set_setup_value(self, guild_id: int, key: str, value: Any) -> None:
        tournament = self.tournaments.get(str(guild_id))
        if tournament is None:
            raise ValueError("Tournament setup no longer exists.")
        previous = copy.deepcopy(tournament)
        tournament[key] = value
        configured = tournament.setdefault("configured", [])
        if key not in configured:
            configured.append(key)
        try:
            self._save_tournaments()
        except TournamentStorageError:
            self.tournaments[str(guild_id)] = previous
            raise

    async def publish_registration_if_ready(self, guild: discord.Guild) -> None:
        tournament = self.tournaments[str(guild.id)]
        if not {"name", "slots", "assigned_role_id"}.issubset(tournament.get("configured", [])):
            return
        channel = guild.get_channel(tournament["registration_channel_id"])
        if not isinstance(channel, discord.TextChannel):
            raise LookupError("Registration channel is unavailable.")
        embed = make_tournament_embed(
            self.get_tournament(guild.id),
            description="Registration is open. Submit your team using the button below.",
        )
        message_id = tournament.get("registration_message_id")
        if message_id:
            try:
                message = await channel.fetch_message(message_id)
                await message.edit(embed=embed, view=self.make_registration_view())
                tournament["setup_complete"] = True
                self._save_tournaments()
                return
            except discord.NotFound:
                pass
        message = await channel.send(embed=embed, view=RegistrationView(self))
        previous_complete = tournament.get("setup_complete", False)
        tournament["registration_message_id"] = message.id
        tournament["setup_complete"] = True
        try:
            self._save_tournaments()
        except TournamentStorageError:
            tournament["setup_complete"] = previous_complete
            try:
                await message.delete()
            except (discord.Forbidden, discord.HTTPException):
                pass
            raise

    async def refresh_registration_embed(self, guild: discord.Guild) -> None:
        tournament = self.tournaments[str(guild.id)]
        message_id = tournament.get("registration_message_id")
        channel = guild.get_channel(tournament["registration_channel_id"])
        if not message_id or not isinstance(channel, discord.TextChannel):
            return
        try:
            message = await channel.fetch_message(message_id)
            await message.edit(
                embed=make_tournament_embed(self.get_tournament(guild.id)),
                view=self.make_registration_view(),
            )
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return

    def create_tournament(self, guild_id: int, tournament: dict[str, Any]) -> None:
        guild_key = str(guild_id)
        if guild_key in self.tournaments:
            raise ValueError("A tournament is already configured here.")
        previous = copy.deepcopy(self.tournaments)
        self.tournaments[guild_key] = tournament
        try:
            self._save_tournaments()
        except TournamentStorageError:
            self.tournaments = previous
            raise

    async def ensure_existing_tournament_channels(self, guild: discord.Guild) -> None:
        guild_key = str(guild.id)
        tournament = self.tournaments[guild_key]
        category = guild.get_channel(tournament.get("category_id"))
        registration_channel = guild.get_channel(tournament.get("registration_channel_id"))
        confirm_channel = guild.get_channel(tournament.get("confirm_channel_id"))
        if (
            not isinstance(category, discord.CategoryChannel)
            or not isinstance(registration_channel, discord.TextChannel)
        ):
            raise LookupError("Tournament category or registration channel is unavailable.")

        previous = copy.deepcopy(tournament)
        created_confirm_channel = False
        try:
            if not isinstance(confirm_channel, discord.TextChannel):
                confirm_channel = await guild.create_text_channel(
                    "confirm-team",
                    category=category,
                    reason="Completed tournament team confirmations",
                )
                created_confirm_channel = True
            await registration_channel.set_permissions(
                guild.default_role,
                view_channel=True,
                send_messages=True,
                read_message_history=True,
            )
            await confirm_channel.set_permissions(
                guild.default_role,
                view_channel=True,
                send_messages=False,
                read_message_history=True,
            )
            tournament["confirm_channel_id"] = confirm_channel.id
            configured = tournament.setdefault("configured", [])
            for key in ("name", "slots"):
                if key not in configured:
                    configured.append(key)
            if tournament.get("assigned_role_id") and "assigned_role_id" not in configured:
                configured.append("assigned_role_id")
            tournament["setup_complete"] = {
                "name", "slots", "assigned_role_id"
            }.issubset(configured)
            self._save_tournaments()
        except (discord.Forbidden, discord.HTTPException, TournamentStorageError):
            self.tournaments[guild_key] = previous
            if created_confirm_channel and isinstance(confirm_channel, discord.TextChannel):
                await confirm_channel.delete(reason="Tournament setup did not complete")
            raise

    async def create_tournament_channels(
        self,
        guild: discord.Guild,
        actor: discord.User | discord.Member,
        tournament: dict[str, Any],
    ) -> dict[str, Any]:
        bot_member = guild.me
        if bot_member is None:
            raise LookupError("Could not resolve the bot's server member.")

        overwrites: dict[Any, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=False,
                read_message_history=True,
            ),
            bot_member: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                embed_links=True,
                manage_channels=True,
            ),
        }
        for role in guild.roles:
            if role.permissions.administrator or role.permissions.manage_guild:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                )
        owner = guild.get_member(guild.owner_id)
        if owner is not None:
            overwrites[owner] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
            )

        category: discord.CategoryChannel | None = None
        try:
            channel_prefix = re.sub(
                r"[^a-z0-9-]+",
                "-",
                tournament["name"].casefold(),
            ).strip("-") or "tournament"
            registration_name = (
                f"{channel_prefix[:100 - len('-registration')]}-registration"
            )
            confirm_suffix = "-confirm-team"
            confirm_name = f"{channel_prefix[:100 - len(confirm_suffix)]}{confirm_suffix}"
            category = await guild.create_category(
                name="Tournament",
                overwrites=overwrites,
                reason=f"Tournament setup by {actor}",
            )
            registration_channel = await guild.create_text_channel(
                registration_name,
                category=category,
                reason="Tournament registration channel",
            )
            confirm_channel = await guild.create_text_channel(
                confirm_name,
                category=category,
                reason="Completed tournament team confirmations",
            )
            await registration_channel.set_permissions(
                guild.default_role,
                view_channel=True,
                send_messages=True,
                read_message_history=True,
            )
            await confirm_channel.set_permissions(
                guild.default_role,
                view_channel=True,
                send_messages=False,
                read_message_history=True,
            )
            saved_tournament = {
                **tournament,
                "category_id": category.id,
                "registration_channel_id": registration_channel.id,
                "confirm_channel_id": confirm_channel.id,
                "setup_complete": False,
                "is_open": True,
                "teams": [],
            }
            self.create_tournament(guild.id, saved_tournament)
            return saved_tournament
        except (discord.Forbidden, discord.HTTPException, TournamentStorageError, ValueError):
            if category is not None:
                await category.delete(reason="Tournament setup did not complete")
            raise

    def reserve_team(
        self,
        guild_id: int,
        captain_id: int,
        name: str,
        member_ids: list[int],
        teammate_igns: str,
        email: str,
    ) -> str:
        tournament = self.tournaments.get(str(guild_id))
        if tournament is None:
            raise ValueError("This server has not set up a tournament yet.")
        if len(tournament["teams"]) >= tournament["slots"]:
            raise ValueError("All tournament slots have been filled.")
        if (
            len(member_ids) not in {MAX_ROSTER_SIZE, MAX_ROSTER_SIZE - 1}
            or len(set(member_ids)) != len(member_ids)
            or captain_id not in member_ids
        ):
            raise ValueError(
                f"A team must have {MAX_ROSTER_SIZE} players, or {MAX_ROSTER_SIZE - 1} "
                f"when the captain is included in the teammate tags."
            )
        normalized_name = name.casefold()
        if any(team["team_name"].casefold() == normalized_name for team in tournament["teams"]):
            raise ValueError("That team name is already registered.")
        if any(
            member_id in team["member_ids"]
            for team in tournament["teams"]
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
        }
        previous = copy.deepcopy(tournament)
        tournament["teams"].append(team)
        tournament["is_open"] = len(tournament["teams"]) < tournament["slots"]
        try:
            self._save_tournaments()
        except TournamentStorageError:
            self.tournaments[str(guild_id)] = previous
            raise
        return team_id

    def find_member_team(self, guild_id: int, member_id: int) -> str | None:
        tournament = self.tournaments.get(str(guild_id))
        if tournament is None:
            return None
        for team in tournament["teams"]:
            if member_id in team["member_ids"]:
                return team["team_name"]
        return None

    def get_user_teams(self, guild_id: int, user_id: int) -> list[tuple[int, dict[str, Any]]]:
        tournament = self.tournaments.get(str(guild_id))
        if tournament is None:
            return []
        return [
            (slot_number, team)
            for slot_number, team in enumerate(tournament["teams"], start=1)
            if team["captain_id"] == user_id
        ]

    def rename_team(self, guild_id: int, team_id: str, name: str) -> None:
        tournament = self.tournaments.get(str(guild_id))
        if tournament is None:
            raise ValueError("This server has not set up a tournament yet.")
        team = next((entry for entry in tournament["teams"] if entry["id"] == team_id), None)
        if team is None:
            raise ValueError("That team registration no longer exists.")
        if any(
            entry["id"] != team_id and entry["team_name"].casefold() == name.casefold()
            for entry in tournament["teams"]
        ):
            raise ValueError("That team name is already registered.")
        previous_name = team["team_name"]
        team["team_name"] = name
        try:
            self._save_tournaments()
        except TournamentStorageError:
            team["team_name"] = previous_name
            raise

    async def find_confirmation_message(
        self,
        guild: discord.Guild,
        team: dict[str, Any],
        *,
        previous_team_name: str | None = None,
    ) -> discord.Message | None:
        tournament = self.tournaments.get(str(guild.id))
        channel_id = tournament.get("confirm_channel_id") if tournament else None
        channel = guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            return None

        message_id = team.get("confirm_message_id")
        message: discord.Message | None = None
        if isinstance(message_id, int):
            try:
                message = await channel.fetch_message(message_id)
            except discord.NotFound:
                message = None

        if message is None:
            expected_titles = {team["team_name"]}
            if previous_team_name is not None:
                expected_titles.add(previous_team_name)
            captain_mention = f"<@{team['captain_id']}>"
            async for candidate in channel.history(limit=2000):
                if any(
                    embed.title in expected_titles
                    and any(
                        field.name == "Captain" and field.value == captain_mention
                        for field in embed.fields
                    )
                    for embed in candidate.embeds
                ):
                    message = candidate
                    break

        if message is not None and team.get("confirm_message_id") != message.id:
            previous_message_id = team.get("confirm_message_id")
            team["confirm_message_id"] = message.id
            try:
                self._save_tournaments()
            except TournamentStorageError:
                if previous_message_id is None:
                    team.pop("confirm_message_id", None)
                else:
                    team["confirm_message_id"] = previous_message_id
                raise
        return message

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
        tournament = self.tournaments.get(str(interaction.guild.id))
        registration_channel_id = (
            tournament.get("registration_channel_id")
            if tournament is not None
            else None
        )
        teams = self.get_user_teams(interaction.guild.id, interaction.user.id)
        if not teams:
            await interaction.response.send_message(
                embed=make_no_slot_embed(registration_channel_id),
                ephemeral=True,
            )
            return
        if changing_name is None:
            embed = discord.Embed(
                description="Here are your registered tournament slots.",
                color=discord.Color.blurple(),
            )
            embed.set_author(name="Tourney Slot Manager", url=SUPPORT_SERVER_URL)
            for slot_number, team in teams[:25]:
                embed.add_field(
                    name=discord.utils.escape_markdown(team["team_name"]),
                    value=(
                        f"**Slot:** {slot_number}\n"
                        f"**Gmail:** {discord.utils.escape_markdown(team['email'])}\n"
                        f"**Team members' IGN:**\n"
                        f"{discord.utils.escape_markdown(team['teammate_igns'])}"
                    ),
                    inline=False,
                )
            await interaction.response.send_message(embed=embed, ephemeral=True)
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

        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            confirmation_message = await self.find_confirmation_message(guild, owned_team)
            self.delete_team(team_id)
        except TournamentStorageError:
            await interaction.followup.send(
                "I couldn't cancel your slot because the tournament data could not be saved.",
                ephemeral=True,
            )
            return
        except (discord.Forbidden, discord.HTTPException):
            await interaction.followup.send(
                "I couldn't access the team confirmation. Your slot was not cancelled; please try again.",
                ephemeral=True,
            )
            return

        warnings: list[str] = []
        if confirmation_message is not None:
            try:
                await confirmation_message.delete()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                warnings.append("I couldn't remove the old confirmation post.")

        remaining_user_teams = self.get_user_teams(guild.id, user_id)
        if not remaining_user_teams:
            tournament = self.tournaments.get(str(guild.id))
            role_id = tournament.get("assigned_role_id") if tournament else None
            role = guild.get_role(role_id) if role_id else None
            if role is not None and isinstance(interaction.user, discord.Member):
                try:
                    await interaction.user.remove_roles(role, reason="Tournament slot cancelled")
                except (discord.Forbidden, discord.HTTPException):
                    warnings.append("I couldn't remove your tournament role.")

        try:
            await self.refresh_registration_embed(guild)
        except (TournamentStorageError, discord.Forbidden, discord.HTTPException):
            warnings.append("I couldn't refresh the registration message.")

        tournament = self.tournaments.get(str(guild.id))
        if tournament is not None:
            for slot_number, team in enumerate(tournament["teams"], start=1):
                try:
                    message = await self.find_confirmation_message(guild, team)
                    if message is not None:
                        await message.edit(
                            embed=make_confirmation_embed(team, slot_number),
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                except (TournamentStorageError, discord.Forbidden, discord.HTTPException):
                    warnings.append("Some confirmation posts could not be updated.")
                    break

        response = "Your tournament slot was cancelled."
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
        old_name = owned_team["team_name"]
        try:
            confirmation_message = await self.find_confirmation_message(
                guild,
                owned_team,
                previous_team_name=old_name,
            )
            self.rename_team(guild.id, team_id, new_name)
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        except (TournamentStorageError, discord.Forbidden, discord.HTTPException):
            await interaction.response.send_message(
                "I couldn't update your team name. Please try again later.",
                ephemeral=True,
            )
            return

        if confirmation_message is None:
            channel_id = self.get_confirm_channel_id(guild.id)
            channel = guild.get_channel(channel_id) if channel_id else None
            if not isinstance(channel, discord.TextChannel):
                try:
                    self.rename_team(guild.id, team_id, old_name)
                except (ValueError, TournamentStorageError):
                    await interaction.response.send_message(
                        "The confirmation channel is unavailable and the previous team name could not be restored. Contact a server manager.",
                        ephemeral=True,
                    )
                    return
                await interaction.response.send_message(
                    "The confirmation channel is unavailable, so the team name was left unchanged.",
                    ephemeral=True,
                )
                return
            try:
                slot_number = next(
                    slot
                    for slot, team in enumerate(
                        self.tournaments[str(guild.id)]["teams"],
                        start=1,
                    )
                    if team["id"] == team_id
                )
                confirmation_message = await channel.send(
                    embed=make_confirmation_embed(owned_team, slot_number),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                owned_team["confirm_message_id"] = confirmation_message.id
                self._save_tournaments()
            except (discord.Forbidden, discord.HTTPException, TournamentStorageError):
                owned_team.pop("confirm_message_id", None)
                if confirmation_message is not None:
                    try:
                        await confirmation_message.delete()
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        logger.warning(
                            "Could not remove incomplete team confirmation %s.",
                            confirmation_message.id,
                        )
                try:
                    self.rename_team(guild.id, team_id, old_name)
                except (ValueError, TournamentStorageError):
                    await interaction.response.send_message(
                        "I couldn't update the confirmation or restore the previous team name. Contact a server manager.",
                        ephemeral=True,
                    )
                    return
                await interaction.response.send_message(
                    "I couldn't update the confirmation post, so the team name was left unchanged.",
                    ephemeral=True,
                )
                return
        else:
            slot_number = next(
                slot
                for slot, team in enumerate(self.tournaments[str(guild.id)]["teams"], start=1)
                if team["id"] == team_id
            )
            try:
                await confirmation_message.edit(
                    embed=make_confirmation_embed(owned_team, slot_number),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                try:
                    self.rename_team(guild.id, team_id, old_name)
                except (ValueError, TournamentStorageError):
                    await interaction.response.send_message(
                        "I couldn't update the confirmation post or restore the previous team name. Contact a server manager.",
                        ephemeral=True,
                    )
                    return
                await interaction.response.send_message(
                    "I couldn't update the confirmation post, so the team name was left unchanged.",
                    ephemeral=True,
                )
                return

        await interaction.response.send_message(
            f"Your team name was changed to **{discord.utils.escape_markdown(new_name)}**.",
            ephemeral=True,
        )

    def delete_team(self, team_id: str) -> None:
        for guild_key, tournament in self.tournaments.items():
            matching_team = next((team for team in tournament["teams"] if team["id"] == team_id), None)
            if matching_team is None:
                continue
            previous = copy.deepcopy(tournament)
            tournament["teams"].remove(matching_team)
            tournament["is_open"] = len(tournament["teams"]) < tournament["slots"]
            try:
                self._save_tournaments()
            except TournamentStorageError:
                self.tournaments[guild_key] = previous
                raise
            return

    def set_registration_open(self, guild_id: int, is_open: bool) -> bool:
        guild_key = str(guild_id)
        tournament = self.tournaments.get(guild_key)
        if tournament is None:
            return False
        if is_open and len(tournament["teams"]) >= tournament["slots"]:
            return False
        if not is_open and len(tournament["teams"]) < tournament["slots"]:
            return False
        previous = tournament["is_open"]
        tournament["is_open"] = is_open
        try:
            self._save_tournaments()
        except TournamentStorageError:
            tournament["is_open"] = previous
            raise
        return True

    def reset_tournament(self, guild_id: int) -> bool:
        guild_key = str(guild_id)
        tournament = self.tournaments.pop(guild_key, None)
        if tournament is None:
            return False
        try:
            self._save_tournaments()
        except TournamentStorageError:
            self.tournaments[guild_key] = tournament
            raise
        return True

    async def manager_only(self, ctx: commands.Context) -> bool:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send("This command can only be used in a server.")
            return False
        if not has_tourney_permission(ctx.author):
            await ctx.send("You need Manage Server or Administrator permission for this command.")
            return False
        return True

    @discord.app_commands.command(name="dtourneym", description="Open the Tourney Manager")
    @discord.app_commands.guild_only()
    async def dtourneym(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return
        if (
            not isinstance(interaction.user, discord.Member)
            or not interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "Only server administrators can use this command.",
                ephemeral=True,
            )
            return

        view = DtmView(self, interaction.user.id, interaction.guild.id)
        await interaction.response.send_message(
            embed=view.make_embed(),
            view=view,
            ephemeral=True,
        )
        view.message = await interaction.original_response()

    @commands.hybrid_group(name="tourney", invoke_without_command=True)
    async def tourney(self, ctx: commands.Context) -> None:
        """Show this server's tournament status."""
        if ctx.guild is None:
            await ctx.send("Tournament commands can only be used in a server.")
            return
        tournament = self.get_tournament(ctx.guild.id)
        if tournament is None:
            await ctx.send("No tournament is configured. A manager can run `/tourney setup`.")
            return
        await ctx.send(embed=make_tournament_embed(tournament))

    @tourney.command(name="setup")
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def setup_tournament(
        self,
        ctx: commands.Context,
    ) -> None:
        """Open the setup panel; create tournament channels when it is saved."""
        if not await self.manager_only(ctx):
            return
        if ctx.guild is None:
            return
        guild = ctx.guild
        bot_member = guild.me
        if bot_member is None:
            await ctx.send("I couldn't resolve my server member. Please try again.")
            return

        tournament = self.tournaments.get(str(guild.id))
        if tournament is not None:
            category = guild.get_channel(tournament.get("category_id"))
            registration_channel = guild.get_channel(tournament.get("registration_channel_id"))
            confirm_channel = guild.get_channel(tournament.get("confirm_channel_id"))
            if (
                not isinstance(category, discord.CategoryChannel)
                or not isinstance(registration_channel, discord.TextChannel)
            ):
                await ctx.send("A tournament channel is missing. Use `/tourney reset` before setting it up again.")
                return
            setup_tournament = tournament
            setup_view = TournamentSetupView(self, guild, setup_tournament)
        else:
            setup_tournament = {
                "name": "Tournament",
                "slots": 16,
                "assigned_role_id": None,
                "configured": [],
            }
            setup_view = TournamentSetupView(
                self,
                guild,
                setup_tournament,
                is_new=True,
            )

        setup_message = await ctx.send(
            embed=make_setup_embed(setup_view.tournament),
            view=setup_view,
        )
        setup_view.message = setup_message
        if setup_view.is_new:
            await ctx.send(
                "Setup panel ready. Set the role, slots, and tournament name, then click Save. "
                "Tournament channels will be created after you save."
            )
        else:
            registration_channel = guild.get_channel(tournament["registration_channel_id"])
            confirm_channel = guild.get_channel(tournament.get("confirm_channel_id"))
            if (
                isinstance(registration_channel, discord.TextChannel)
                and isinstance(confirm_channel, discord.TextChannel)
            ):
                await ctx.send(
                    f"Setup panel ready. Registration: {registration_channel.mention}; "
                    f"confirm team: {confirm_channel.mention}. "
                    "Set the role, slots, and tournament name in the panel to publish registration."
                )
            else:
                await ctx.send(
                    "Setup panel ready. Update the tournament details, then click Save to publish registration."
                )

    @tourney.command(name="registrations", aliases=["list"])
    async def list_registrations(self, ctx: commands.Context) -> None:
        """Show registered teams."""
        if ctx.guild is None:
            await ctx.send("This command can only be used in a server.")
            return
        tournament = self.tournaments.get(str(ctx.guild.id))
        if tournament is None:
            await ctx.send("Set up a tournament first with `/tourney setup`.")
            return
        teams = tournament["teams"]
        if not teams:
            await ctx.send("There are no team registrations yet.")
            return
        lines = []
        for index, team in enumerate(teams, start=1):
            roster = team["member_ids"]
            lines.append(
                f"**{index}. {discord.utils.escape_markdown(team['team_name'])}** "
                f"| Captain: <@{team['captain_id']}> | Players: {len(roster)}"
            )
        for start in range(0, len(lines), 20):
            embed = discord.Embed(
                title="Tournament registrations",
                description="\n".join(lines[start : start + 20]),
                color=discord.Color.blurple(),
            )
            await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @tourney.command(name="close")
    async def close_registrations(self, ctx: commands.Context) -> None:
        """Close tournament registrations."""
        if not await self.manager_only(ctx) or ctx.guild is None:
            return
        try:
            updated = self.set_registration_open(ctx.guild.id, False)
        except TournamentStorageError:
            await ctx.send("I couldn't save this change locally. Please try again later.")
            return
        if not updated:
            tournament = self.tournaments.get(str(ctx.guild.id))
            if tournament is None:
                await ctx.send("Set up a tournament first with `/tourney setup`.")
            else:
                await ctx.send(
                    "Registrations cannot be closed until all tournament slots are full."
                )
            return
        await ctx.send("Tournament slots are full. Registrations are closed.")

    @tourney.command(name="open")
    async def open_registrations(self, ctx: commands.Context) -> None:
        """Open tournament registrations."""
        if not await self.manager_only(ctx) or ctx.guild is None:
            return
        try:
            updated = self.set_registration_open(ctx.guild.id, True)
        except TournamentStorageError:
            await ctx.send("I couldn't save this change locally. Please try again later.")
            return
        if not updated:
            tournament = self.tournaments.get(str(ctx.guild.id))
            if tournament is None:
                await ctx.send("Set up a tournament first with `/tourney setup`.")
            else:
                await ctx.send("All tournament slots are full; registrations cannot be reopened.")
            return
        await ctx.send("Tournament registrations are open again.")

    @tourney.command(name="reset")
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def reset_tournament_command(self, ctx: commands.Context) -> None:
        """Remove tournament configuration, registrations, and its channels."""
        if not await self.manager_only(ctx) or ctx.guild is None:
            return
        tournament = self.tournaments.get(str(ctx.guild.id))
        if tournament is None:
            await ctx.send("There is no tournament configured in this server.")
            return

        reason = f"Tournament reset by {ctx.author}"
        for key in (
            "registration_channel_id",
            "confirm_channel_id",
            "results_channel_id",
        ):
            channel_id = tournament.get(key)
            if not isinstance(channel_id, int):
                continue
            channel = ctx.guild.get_channel(channel_id)
            if not isinstance(channel, discord.TextChannel):
                continue
            try:
                await channel.delete(reason=reason)
            except (discord.Forbidden, discord.HTTPException):
                await ctx.send(
                    f"I couldn't delete the tournament channel {channel.mention}. "
                    "Check my Manage Channels permission, then run `/tourney reset` again."
                )
                return

        category_id = tournament.get("category_id")
        if isinstance(category_id, int):
            category = ctx.guild.get_channel(category_id)
            if isinstance(category, discord.CategoryChannel):
                try:
                    await category.delete(reason=reason)
                except (discord.Forbidden, discord.HTTPException):
                    await ctx.send(
                        f"I couldn't delete the tournament category {category.name}. "
                        "Check my Manage Channels permission, then run `/tourney reset` again."
                    )
                    return

        try:
            removed = self.reset_tournament(ctx.guild.id)
        except TournamentStorageError:
            await ctx.send("I couldn't remove tournament data from local storage. Please try again later.")
            return
        if not removed:
            await ctx.send("There is no tournament configured in this server.")
            return
        await ctx.send("Tournament configuration, registrations, channels, and category were removed.")

    async def cog_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, commands.MissingPermissions):
            await ctx.send("You need Manage Server or Administrator permission for this command.")
        elif isinstance(error, commands.BotMissingPermissions):
            await ctx.send("I need Manage Channels permission to set up a tournament.")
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
            message = "I need Manage Channels permission to set up a tournament."
        else:
            raise error
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Tourney(bot))