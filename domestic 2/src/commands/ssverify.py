import asyncio
import hashlib
import io
import logging
from typing import Any

import discord
from discord.ext import commands


SCREENSHOT_PLATFORMS = (
    ("YouTube", "youtube", "▶️"),
    ("Instagram", "instagram", "📸"),
    ("Rooter", "rooter", "🎮"),
    ("Stan", "stan", "📺"),
    ("Any SS", "any", "🖼️"),
)
logger = logging.getLogger(__name__)


async def delete_interaction_response_later(
    interaction: discord.Interaction,
    delay: float = 10,
) -> None:
    await asyncio.sleep(delay)
    try:
        await interaction.delete_original_response()
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass


def schedule_interaction_response_deletion(interaction: discord.Interaction) -> None:
    asyncio.create_task(delete_interaction_response_later(interaction))


def has_setup_permission(member: discord.Member) -> bool:
    permissions = member.guild_permissions
    return permissions.administrator or permissions.manage_guild


def build_panel_embed(settings: dict[str, Any]) -> discord.Embed:
    channel = settings.get("channel")
    role = settings.get("role")
    required_ss = settings.get("required_ss")
    platform = settings.get("platform")
    page_name = settings.get("page_name")

    embed = discord.Embed(
        title="Welcome to Domestic ssverification system",
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="Channel",
        value=f"{channel.mention} (`{channel.id}`)" if channel else "Not set",
        inline=False,
    )
    embed.add_field(
        name="Role",
        value=f"{role.mention} (`{role.id}`)" if role else "Not set",
        inline=False,
    )
    embed.add_field(
        name="Required SS",
        value=str(required_ss) if required_ss else "Not set (maximum 4)",
        inline=False,
    )
    platform_label = next(
        (label for label, value, _emoji in SCREENSHOT_PLATFORMS if value == platform),
        None,
    )
    embed.add_field(name="Screenshot Type", value=platform_label or "Not set", inline=False)
    embed.add_field(name="Page Name", value=page_name or "Not set", inline=False)
    return embed


async def delete_message_after_delay(message: discord.Message, delay: float) -> None:
    await asyncio.sleep(delay)
    try:
        await message.delete()
    except discord.NotFound:
        pass
    except discord.Forbidden:
        logger.warning("Missing permission to delete SS verification message %s.", message.id)
    except discord.HTTPException:
        logger.exception("Discord failed to delete SS verification message %s.", message.id)


def schedule_message_deletion(message: discord.Message, delay: float) -> None:
    asyncio.create_task(delete_message_after_delay(message, delay))


def is_image_message(message: discord.Message) -> bool:
    return any(
        attachment.content_type is not None
        and attachment.content_type.startswith("image/")
        for attachment in message.attachments
    )


class ChannelPickerView(discord.ui.View):
    def __init__(self, cog: "SSVerify", author_id: int, panel: "SSVerifyPanelView"):
        super().__init__(timeout=120)
        self.cog = cog
        self.author_id = author_id
        self.panel = panel
        self.add_item(
            discord.ui.ChannelSelect(
                placeholder="Choose the screenshot review channel",
                channel_types=[discord.ChannelType.text, discord.ChannelType.news],
                min_values=1,
                max_values=1,
            )
        )
        self.children[0].callback = self.select_channel

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member) or not has_setup_permission(interaction.user):
            await interaction.response.send_message(
                f"{interaction.user.mention} You dont have manage-server permmision ",
                ephemeral=True,
            )
            return False
        return True

    async def select_channel(self, interaction: discord.Interaction) -> None:
        selected_channel = self.children[0].values[0]
        if interaction.guild is None:
            await interaction.response.edit_message(
                content="This channel selector can only be used in a server.",
                view=None,
            )
            return

        channel = interaction.guild.get_channel(selected_channel.id)
        if channel is None:
            try:
                channel = await interaction.guild.fetch_channel(selected_channel.id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None

        if not isinstance(channel, discord.TextChannel):
            await interaction.response.edit_message(
                content="I couldn't resolve that as a text channel. Please select another channel.",
                view=None,
            )
            return

        self.cog.settings.setdefault(interaction.guild_id, {})["channel"] = channel
        await self.panel.refresh_panel()
        await interaction.response.edit_message(
            content=f"Review channel set to {channel.mention} (`{channel.id}`).",
            view=None,
        )


class ScreenshotTypePickerView(discord.ui.View):
    def __init__(
        self,
        cog: "SSVerify",
        panel: "SSVerifyPanelView",
        guild: discord.Guild | None,
    ):
        super().__init__(timeout=120)
        self.cog = cog
        self.panel = panel
        emoji_names = {
            "youtube": "youtube",
            "instagram": "rnx_instagram",
        }
        options = []
        for label, value, fallback_emoji in SCREENSHOT_PLATFORMS:
            custom_name = emoji_names.get(value)
            custom_emoji = (
                next(
                    (
                        emoji
                        for emoji in guild.emojis
                        if emoji.available and emoji.name.casefold() == custom_name.casefold()
                    ),
                    None,
                )
                if guild is not None and custom_name is not None
                else None
            )
            options.append(
                discord.SelectOption(
                    label=label,
                    value=value,
                    emoji=custom_emoji or fallback_emoji,
                )
            )
        self.add_item(
            discord.ui.Select(
                placeholder="What type of screenshot do you want to verify?",
                options=options,
                min_values=1,
                max_values=1,
            )
        )
        self.children[0].callback = self.select_type

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member) or not has_setup_permission(interaction.user):
            await interaction.response.send_message(
                f"{interaction.user.mention} You dont have manage-server permmision ",
                ephemeral=True,
            )
            return False
        return True

    async def select_type(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.edit_message(content="Use this in a server.", view=None)
            return
        value = self.children[0].values[0]
        self.cog.settings.setdefault(interaction.guild_id, {})["platform"] = value
        await self.panel.refresh_panel()
        label = next(label for label, option, _emoji in SCREENSHOT_PLATFORMS if option == value)
        await interaction.response.edit_message(
            content=f"Embed {label} selected.",
            embed=None,
            view=None,
        )


class PageNameModal(discord.ui.Modal, title="Set Page Name"):
    page_name_input = discord.ui.TextInput(
        label="Exact channel/page name",
        placeholder="Enter the name that screenshots must match",
        max_length=100,
    )

    def __init__(self, cog: "SSVerify", panel: "SSVerifyPanelView"):
        super().__init__(timeout=180)
        self.cog = cog
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Use this in a server.", ephemeral=True)
            return
        page_name = self.page_name_input.value.strip()
        if not page_name:
            await interaction.response.send_message("Page name cannot be empty.", ephemeral=True)
            return
        self.cog.settings.setdefault(interaction.guild_id, {})["page_name"] = page_name
        await self.panel.refresh_panel()
        await interaction.response.send_message(f"Page name set to **{page_name}**.", ephemeral=True)


class RequiredScreenshotsModal(discord.ui.Modal, title="Set Required Screenshots"):
    count_input = discord.ui.TextInput(
        label="Number of screenshots (1-4)",
        placeholder="Enter 1, 2, 3, or 4",
        min_length=1,
        max_length=1,
    )

    def __init__(self, cog: "SSVerify", panel: "SSVerifyPanelView"):
        super().__init__(timeout=180)
        self.cog = cog
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        value = self.count_input.value.strip()
        if value not in {"1", "2", "3", "4"}:
            await interaction.response.send_message(
                "Usage: only 4 SS only. Choose a number from 1 to 4.",
                ephemeral=True,
            )
            return

        if interaction.guild_id is None:
            await interaction.response.send_message("Use this in a server.", ephemeral=True)
            return
        self.cog.settings.setdefault(interaction.guild_id, {})["required_ss"] = int(value)
        await self.panel.refresh_panel()
        await interaction.response.send_message(
            f"Required screenshots set to {value}.",
            ephemeral=True,
        )


class SSVerifyDetailsModal(discord.ui.Modal, title="Enter Team Details"):
    team_name = discord.ui.TextInput(
        label="Enter your team name",
        max_length=100,
    )
    player_igns = discord.ui.TextInput(
        label="Player IGNs (one per line, up to 4)",
        placeholder="1st player IGN\n2nd player IGN\n3rd player IGN\n4th player IGN",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=500,
    )

    def __init__(
        self,
        cog: "SSVerify",
        author: discord.Member,
        source_channel: discord.abc.Messageable,
        guild: discord.Guild,
        submission_channel: discord.TextChannel,
        required_ss: int,
        role: discord.Role,
        platform: str,
    ):
        super().__init__(timeout=300)
        self.cog = cog
        self.author = author
        self.source_channel = source_channel
        self.guild = guild
        self.submission_channel = submission_channel
        self.required_ss = required_ss
        self.role = role
        self.platform = platform

    async def on_submit(self, interaction: discord.Interaction) -> None:
        settings = self.cog.settings.get(self.guild.id, {})
        expected_platform = settings.get("platform")

        if expected_platform != "any" and self.platform != expected_platform:
            expected_label = next(
                (label for label, value, _emoji in SCREENSHOT_PLATFORMS if value == expected_platform),
                "the configured platform",
            )
            await interaction.response.send_message(
                embed=discord.Embed(
                    description=f"{self.author.mention}, send a valid **{expected_label}** screenshot.",
                    color=discord.Color.red(),
                ),
                ephemeral=True,
            )
            return

        player_values = [
            value.strip()
            for value in self.player_igns.value.splitlines()
            if value.strip()
        ]
        if len(player_values) > 4:
            await interaction.response.send_message(
                "Enter no more than four player IGNs.",
                ephemeral=True,
            )
            return

        remaining_images = self.required_ss
        await interaction.response.send_message(
            f"Upload exactly {remaining_images} screenshot image(s) in this channel within 5 minutes.",
            ephemeral=True,
        )
        try:
            upload_message = await self.cog.bot.wait_for(
                "message",
                timeout=300,
                check=lambda message: (
                    message.author.id == self.author.id
                    and message.guild is not None
                    and message.guild.id == self.guild.id
                    and message.channel.id == self.source_channel.id
                    and is_image_message(message)
                ),
            )
        except asyncio.TimeoutError:
            asyncio.create_task(delete_interaction_response_later(interaction, 5))
            await self.source_channel.send(
                f"{self.author.mention}, screenshot submission expired. Please try again.",
                delete_after=5,
            )
            return

        image_attachments = [
            attachment
            for attachment in upload_message.attachments
            if attachment.content_type and attachment.content_type.startswith("image/")
        ]
        if len(upload_message.attachments) != remaining_images or len(image_attachments) != remaining_images:
            schedule_message_deletion(upload_message, 5)
            await self.source_channel.send(
                f"{self.author.mention}, upload exactly {remaining_images} image attachment(s). "
                f"Received {len(upload_message.attachments)} attachment(s), "
                f"including {len(image_attachments)} image(s). Please try again.",
                delete_after=5,
            )
            return

        players = "\n".join(
            f"{index}. {name}" for index, name in enumerate(player_values, start=1)
        ) or "Not provided"

        screenshot_keys = []
        screenshot_files: list[discord.File] = []
        for attachment in image_attachments:
            try:
                file_bytes = await attachment.read()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                await self.source_channel.send(
                    f"{self.author.mention}, I couldn't read one of those screenshots. Please submit again.",
                    delete_after=5,
                )
                schedule_message_deletion(upload_message, 5)
                return
            screenshot_keys.append(f"sha256:{hashlib.sha256(file_bytes).hexdigest()}")
            safe_filename = attachment.filename.replace("/", "_").replace("\\", "_")
            filename = f"screenshot_{len(screenshot_files) + 1}_{safe_filename}"
            screenshot_files.append(
                discord.File(io.BytesIO(file_bytes), filename=filename)
            )

        known_screenshots = self.cog.seen_screenshots.setdefault(self.guild.id, set())
        if len(set(screenshot_keys)) != len(screenshot_keys) or any(
            key in known_screenshots for key in screenshot_keys
        ):
            await self.source_channel.send(
                embed=discord.Embed(
                    description=f"{self.author.mention}, same screenshot detected. Please take different ID screenshots.",
                    color=discord.Color.red(),
                ),
                delete_after=5,
            )
            schedule_message_deletion(upload_message, 5)
            return

        embed = discord.Embed(
            title="Screenshot Verification: Awaiting Review",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="User", value=self.author.mention, inline=False)
        embed.add_field(name="Team Name", value=self.team_name.value.strip(), inline=False)
        platform_label = next(
            label for label, value, _emoji in SCREENSHOT_PLATFORMS if value == self.platform
        )
        embed.add_field(name="Screenshot Type", value=platform_label, inline=False)
        embed.add_field(name="Player IGNs", value=players, inline=False)
        embed.add_field(
            name="Screenshots",
            value="The submitted screenshots are attached below.",
            inline=False,
        )
        if screenshot_files:
            embed.set_image(url=f"attachment://{screenshot_files[0].filename}")
        try:
            embed.description = (
                "Image files need a moderator to inspect them before approval. "
                f"The configured role is {self.role.mention}."
            )
            await self.submission_channel.send(
                embed=embed,
                view=SSReviewView(
                    self.author,
                    self.role,
                    upload_message,
                ),
                files=screenshot_files,
            )
        except discord.Forbidden:
            await self.source_channel.send(
                f"{self.author.mention}, I couldn't write to the private ssveried channel.",
                delete_after=5,
            )
            schedule_message_deletion(upload_message, 5)
            return
        except discord.HTTPException:
            await self.source_channel.send(
                f"{self.author.mention}, I couldn't submit those screenshots. Please try again.",
                delete_after=5,
            )
            schedule_message_deletion(upload_message, 5)
            return

        self.cog.seen_screenshots[self.guild.id].update(screenshot_keys)

        await self.source_channel.send(
            f"{self.author.mention}, your screenshots were sent to moderators for review.",
            delete_after=5,
        )


class SSReviewView(discord.ui.View):
    def __init__(
        self,
        target_user: discord.Member,
        role: discord.Role,
        source_message: discord.Message,
    ):
        super().__init__(timeout=None)
        self.target_user = target_user
        self.role = role
        self.source_message = source_message
        self.review_message: discord.Message | None = None

    async def delete_source_screenshot(self) -> None:
        try:
            await self.source_message.delete()
        except discord.NotFound:
            pass
        except discord.Forbidden:
            logger.warning(
                "Missing permission to delete screenshot submission %s after review.",
                self.source_message.id,
            )
        except discord.HTTPException:
            logger.exception(
                "Discord failed to delete screenshot submission %s after review.",
                self.source_message.id,
            )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        member = interaction.user
        if not isinstance(member, discord.Member) or not (
            member.guild_permissions.manage_roles
            or member.guild_permissions.administrator
            or member.guild_permissions.manage_guild
        ):
            await interaction.response.send_message(
                "You need Manage Roles, Manage Server, or Administrator permission to review this request.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success)
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        member = self.target_user
        if member.guild != interaction.guild:
            try:
                member = await interaction.guild.fetch_member(self.target_user.id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                await interaction.response.send_message(
                    "The applicant is no longer available in this server.",
                    ephemeral=True,
                )
                return

        try:
            await member.add_roles(self.role, reason=f"Screenshot verification approved by {interaction.user}")
        except discord.Forbidden:
            await interaction.response.send_message(
                "I can't assign that role. Move my highest role above the configured role and check Manage Roles.",
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            await interaction.response.send_message(
                "Discord could not assign the role. Please try again.",
                ephemeral=True,
            )
            return

        try:
            await member.send("Your screenshot verification was approved and your role has been assigned.")
        except discord.Forbidden:
            pass
        await interaction.response.edit_message(
            content=f"Approved {member.mention}; assigned {self.role.mention}.",
            embed=None,
            view=None,
        )
        await self.delete_source_screenshot()

    @discord.ui.button(label="Reject", style=discord.ButtonStyle.danger)
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.review_message = interaction.message
        await interaction.response.send_modal(SSRejectReasonModal(self))


class SSRejectReasonModal(discord.ui.Modal, title="Reject Screenshot Verification"):
    reason = discord.ui.TextInput(
        label="Reason for rejection",
        placeholder="Explain why this screenshot was not approved",
        style=discord.TextStyle.paragraph,
        max_length=1000,
    )

    def __init__(self, review_view: SSReviewView):
        super().__init__(timeout=300)
        self.review_view = review_view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        reason = self.reason.value.strip()
        if not reason:
            await interaction.response.send_message(
                "Please enter a rejection reason.",
                ephemeral=True,
            )
            return

        target_user = self.review_view.target_user
        try:
            await target_user.send(
                f"{target_user.mention}, your screenshot verification was rejected.\n"
                f"**Reason:** {reason}"
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "The user was rejected, but I couldn't DM them. They may have DMs disabled.",
                ephemeral=True,
            )
        except discord.HTTPException:
            logger.exception("Could not DM rejection reason to user %s.", target_user.id)
            await interaction.response.send_message(
                "The user was rejected, but Discord couldn't deliver the rejection DM.",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                f"Rejected {target_user.mention}; the reason was sent by DM.",
                ephemeral=True,
            )

        review_message = self.review_view.review_message
        if review_message is not None:
            await review_message.edit(
                content=f"Rejected {target_user.mention}. Reason: {reason}",
                embed=None,
                view=None,
            )
        await self.review_view.delete_source_screenshot()


class SSVerifyPanelView(discord.ui.View):
    def __init__(self, cog: "SSVerify", author: discord.Member):
        super().__init__(timeout=900)
        self.cog = cog
        self.author = author
        self.panel_message: discord.Message | None = None

    async def refresh_panel(self) -> None:
        if self.panel_message is not None:
            await self.panel_message.edit(
                embed=build_panel_embed(self.cog.settings.get(self.author.guild.id, {})),
                view=self,
            )

    @discord.ui.button(label="Channel", style=discord.ButtonStyle.primary, row=0)
    async def set_channel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not isinstance(interaction.user, discord.Member) or not has_setup_permission(interaction.user):
            await interaction.response.send_message(
                f"{interaction.user.mention} You dont have manage-server permmision ",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            "Select the channel where verification requests should be reviewed.",
            view=ChannelPickerView(self.cog, self.author.id, self),
            ephemeral=True,
        )

    @discord.ui.button(label="Role", style=discord.ButtonStyle.primary, row=0)
    async def set_role(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not isinstance(interaction.user, discord.Member) or not has_setup_permission(interaction.user):
            await interaction.response.send_message(
                f"{interaction.user.mention} You dont have manage-server permmision ",
                ephemeral=True,
            )
            return
        if interaction.guild is None or interaction.channel is None:
            await interaction.response.send_message(
                "This role setup can only be used in a server channel.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            f"{interaction.user.mention}, please mention the server role you want to give "
            "after screenshot approval. Reply in this channel within 2 minutes.",
        )
        schedule_interaction_response_deletion(interaction)

        try:
            role_message = await self.cog.bot.wait_for(
                "message",
                timeout=120,
                check=lambda message: (
                    message.author.id == interaction.user.id
                    and message.guild is not None
                    and message.guild.id == interaction.guild_id
                    and message.channel.id == interaction.channel_id
                ),
            )
        except asyncio.TimeoutError:
            await interaction.channel.send(
                f"{interaction.user.mention}, role setup expired. Click the Role button to try again.",
                delete_after=10,
            )
            return

        if len(role_message.role_mentions) != 1:
            await interaction.channel.send(
                f"{interaction.user.mention}, please mention exactly one server role. Click Role to try again.",
                delete_after=10,
            )
            return

        role = role_message.role_mentions[0]
        if role.guild.id != interaction.guild.id:
            await interaction.channel.send(
                f"{interaction.user.mention}, please select a role from this server.",
                delete_after=10,
            )
            return

        self.cog.settings.setdefault(interaction.guild.id, {})["role"] = role
        await self.refresh_panel()
        await interaction.channel.send(
            f"{interaction.user.mention}, verification role set to {role.mention} (`{role.id}`).",
            delete_after=10,
        )

    @discord.ui.button(label="Required SS", style=discord.ButtonStyle.primary, row=0)
    async def set_required_ss(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not isinstance(interaction.user, discord.Member) or not has_setup_permission(interaction.user):
            await interaction.response.send_message(
                f"{interaction.user.mention} You dont have manage-server permmision ",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(RequiredScreenshotsModal(self.cog, self))

    @discord.ui.button(label="Screenshot Type", style=discord.ButtonStyle.primary, row=1)
    async def set_screenshot_type(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not isinstance(interaction.user, discord.Member) or not has_setup_permission(interaction.user):
            await interaction.response.send_message(
                f"{interaction.user.mention} You dont have manage-server permmision ",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            embed=discord.Embed(
                title="What type of screenshot do you want to verify",
                color=discord.Color.blurple(),
            ),
            view=ScreenshotTypePickerView(self.cog, self, interaction.guild),
            ephemeral=True,
        )

    @discord.ui.button(label="Page Name", style=discord.ButtonStyle.primary, row=1)
    async def set_page_name(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not isinstance(interaction.user, discord.Member) or not has_setup_permission(interaction.user):
            await interaction.response.send_message(
                f"{interaction.user.mention} You dont have manage-server permmision ",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(PageNameModal(self.cog, self))

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success, row=2)
    async def confirm_setup(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not isinstance(interaction.user, discord.Member) or not has_setup_permission(interaction.user):
            await interaction.response.send_message(
                f"{interaction.user.mention} You dont have manage-server permmision ",
                ephemeral=True,
            )
            return

        settings = self.cog.settings.get(self.author.guild.id, {})
        channel = settings.get("channel")
        role = settings.get("role")
        required_ss = settings.get("required_ss")
        platform = settings.get("platform")
        page_name = settings.get("page_name")
        if channel is None or role is None or required_ss is None or platform is None or not page_name:
            await interaction.response.send_message(
                "Setup is incomplete. Configure Channel, Role, Required SS, Screenshot Type, and Page Name first.",
                ephemeral=True,
            )
            return

        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Use this in a server.", ephemeral=True)
            return
        bot_member = guild.me
        if bot_member is None or not channel.permissions_for(bot_member).manage_messages:
            await interaction.response.send_message(
                "I need Manage Messages permission in the selected channel to remove non-screenshot messages and submitted screenshots.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            submission_channel = await self.cog.ensure_submission_channel(guild)
            settings["submission_channel"] = submission_channel
            await channel.send(
                embed=discord.Embed(
                    title="Submit Screenshot",
                    description=(
                        f"Submit your screenshot proof here. Required screenshots: **{required_ss}**.\n"
                        f"Platform: **{next(label for label, value, _emoji in SCREENSHOT_PLATFORMS if value == platform)}**\n"
                        f"Page: **{page_name}**\n"
                        "Click below to enter your team name and player IGNs, then upload your screenshots in this channel."
                    ),
                    color=discord.Color.blurple(),
                ),
                view=SSPublicSubmitView(self.cog),
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "I can't post in the selected channel. Check my View Channel, Send Messages, and Embed Links permissions.",
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            await interaction.followup.send(
                "Discord couldn't create or secure the ssveried channel or publish the submission panel.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(
            f"Submission panel posted in {channel.mention}. Private submission log: {submission_channel.mention}.",
            ephemeral=True,
        )


class SSPublicSubmitView(discord.ui.View):
    def __init__(self, cog: "SSVerify"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Submit Screenshot",
        style=discord.ButtonStyle.primary,
        custom_id="ssverify:submit_screenshot",
    )
    async def submit_screenshot(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Use this button in a server.", ephemeral=True)
            return

        settings = self.cog.settings.get(interaction.guild.id, {})
        if any(
            settings.get(key) is None
            for key in ("submission_channel", "role", "required_ss", "platform", "page_name")
        ):
            await interaction.response.send_message(
                "Screenshot verification is not configured yet. Ask a server admin to finish setup.",
                ephemeral=True,
            )
            return

        verification_role = settings["role"]
        if any(role.id == verification_role.id for role in interaction.user.roles):
            already_verified_embed = discord.Embed(
                description=f"{interaction.user.mention} Your ss is already verifyed.",
                color=discord.Color.green(),
            )
            await interaction.response.send_message(
                embed=already_verified_embed,
                allowed_mentions=discord.AllowedMentions(users=[interaction.user]),
                ephemeral=True,
            )
            return

        if not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                "This submission panel must be used in a text channel.",
                ephemeral=True,
            )
            return

        await interaction.response.send_modal(
            SSVerifyDetailsModal(
                self.cog,
                interaction.user,
                interaction.channel,
                interaction.guild,
                settings["submission_channel"],
                settings["required_ss"],
                settings["role"],
                settings["platform"],
            )
        )


class SSVerify(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.settings: dict[int, dict[str, Any]] = {}
        self.seen_screenshots: dict[int, set[str]] = {}

    async def ensure_submission_channel(self, guild: discord.Guild) -> discord.TextChannel:
        bot_member = guild.me
        if bot_member is None and self.bot.user is not None:
            bot_member = await guild.fetch_member(self.bot.user.id)
        if bot_member is None:
            raise discord.HTTPException(response=None, message="Bot member could not be resolved")

        channel = discord.utils.get(guild.text_channels, name="ssveried")
        overwrites: dict[Any, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            bot_member: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                embed_links=True,
                attach_files=True,
                manage_channels=True,
            ),
        }
        owner = guild.get_member(guild.owner_id)
        if owner is not None:
            overwrites[owner] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
            )
        for role_item in guild.roles:
            if role_item.permissions.administrator:
                overwrites[role_item] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                )

        if channel is None:
            channel = await guild.create_text_channel(
                "ssveried",
                overwrites=overwrites,
                reason="Private screenshot verification submissions",
            )
        else:
            for target, overwrite in overwrites.items():
                await channel.set_permissions(target, overwrite=overwrite)

        return channel

    async def cog_load(self) -> None:
        self.bot.add_view(SSPublicSubmitView(self))

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.guild is None:
            return
        settings = self.settings.get(message.guild.id, {})
        submission_channel = settings.get("channel")
        if submission_channel is None or message.channel.id != submission_channel.id:
            return
        if is_image_message(message):
            return

        schedule_message_deletion(message, 1)
        try:
            warning = await message.reply(
                "Send only ss do not send any massage.",
                mention_author=False,
                delete_after=5,
            )
        except (discord.Forbidden, discord.HTTPException):
            logger.exception(
                "Could not warn about a non-screenshot message in channel %s.",
                message.channel.id,
            )
            return
        schedule_message_deletion(warning, 5)

    @commands.hybrid_command(
        name="ssverify",
        description="Configure screenshot verification",
    )
    async def ssverify(self, ctx: commands.Context) -> None:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            await ctx.send("Use this command in a server.", delete_after=10)
            return
        if not has_setup_permission(ctx.author):
            await ctx.send(
                f"{ctx.author.mention} You dont have manage-server permmision ",
                delete_after=10,
            )
            return

        view = SSVerifyPanelView(self, ctx.author)
        message = await ctx.send(
            embed=build_panel_embed(self.settings.get(ctx.guild.id, {})),
            view=view,
        )
        view.panel_message = message


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SSVerify(bot))