import discord 
from discord.ext import commands  
import config 
from discord import ui


intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.guilds = True

bot = commands.Bot(command_prefix='D', intents=intents, help_command=None, case_insensitive=True)


async def setup_hook():
    await bot.load_extension("commands.ssverify")
    await bot.load_extension("tourny.tourney")
    await bot.load_extension("scrims.scrim")


bot.setup_hook = setup_hook


@bot.event
async def on_ready():
    print('Bot is ready')
    await bot.tree.sync()


@bot.tree.command(name="ping", description="Domestic ping command")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message('Pong!')


@bot.tree.command(name="embed", description="Domestic embed section ")
async def embed(inter: discord.Interaction):
    embed = discord.Embed(title="Domestic Help Center!", description="Welcome to domestic help center. ", color=0x00ff00)
    await inter.response.send_message(embed=embed )


@bot.tree.command(name="clear", description="Clears a specified number of messages from the channel.")
@commands.has_permissions(manage_messages= True)
@commands.bot_has_permissions(manage_messages= True)
async def clear(interaction: discord.Interaction, amount: int):
    await interaction.response.defer(thinking=True , ephemeral=True)

    await interaction.channel.purge(limit=amount)
    await interaction.followup.send(f"Cleared {amount} messages.", ephemeral=True)


@clear.error
async def on_error(interaction: discord.Interaction, error: commands.CommandError):
    if isinstance(error, commands.MissingPermissions):
        await interaction.response.send_message(
            "You do not have permission to use this command.", ephemeral=True
            )
    elif isinstance(error, commands.BotMissingPermissions):
         await interaction.response.send_message(  
                "I do not have permission to manage messages.", ephemeral=True
         )


@bot.command()
@commands.has_permissions(manage_messages=True)
async def clear(ctx, amount: int):
    await ctx.channel.purge(limit=amount + 1)
    await ctx.send(f"Cleared {amount} messages.", delete_after=5)


@clear.error
async def clear_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send(f"{ctx.author.mention}, you dont have permission to clear massages.", delete_after=10)




@bot.tree.command(
    name="embed_builder",
    description="Create custom embed"
)
async def embed_builder(interaction: discord.Interaction):
    view = EmbedBuilderView(interaction.user)

    await interaction.response.send_message(
        content="**Domestic Bot Embed Section**",
        embed=view.preview_embed,
        view=view,
        ephemeral=True
    )


class TitleModal(ui.Modal, title="Embed Title"):
    title = ui.TextInput(label="Title", placeholder="Enter the title of the embed", max_length=256)

    def __init__(self, main_view):
        super().__init__()
        self.main_view = main_view

    async def on_submit(self, interaction: discord.Interaction):
       self.main_view.embed_title = self.title_input.value
       self.main_view.update_preview()
       await interaction.response.edit_message(
        embed=self.main_view.preview_embed,
        view=self.main_view
    )


class DescModal(ui.Modal, title="Embed Description"):
    desc_input = ui.TextInput(
        label="Description",
        style=discord.TextStyle.paragraph,
        placeholder="Enter description...",
        max_length=4000
    )

    def __init__(self, main_view):
        super().__init__()
        self.main_view = main_view

    async def on_submit(self, interaction: discord.Interaction):
        self.main_view.embed_desc = self.desc_input.value
        self.main_view.update_preview()
        await interaction.response.edit_message(
            embed=self.main_view.preview_embed,
            view=self.main_view
        )


class EmbedBuilderView(ui.View):
    def __init__(self, author: discord.Member):
        super().__init__(timeout=300)
        self.author = author
        self.embed_title = "Title goes here"
        self.embed_desc = "Description goes here"
        self.selected_channel = None
        self.preview_embed = None
        self.update_preview()

    def update_preview(self):
        self.preview_embed = discord.Embed(
            title=self.embed_title,
            description=self.embed_desc,
            color=discord.Color.blue()
        )
        self.preview_embed.set_footer(
            text=f"Channel: {self.selected_channel.mention if self.selected_channel else 'None'}"
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user != self.author:
            await interaction.response.send_message(
                "Not allowed",
                ephemeral=True
            )
            return False
        return True

    @ui.button(label="Title", style=discord.ButtonStyle.primary, row=0)
    async def set_title(self, interaction: discord.Interaction, button: ui.Button):
        await interaction.response.send_modal(TitleModal(self))

    @ui.button(label="Description", style=discord.ButtonStyle.primary, row=0)
    async def set_desc(self, interaction: discord.Interaction, button: ui.Button):
        await interaction.response.send_modal(DescModal(self))

    @ui.select(
        cls=ui.ChannelSelect,
        placeholder="Select Channel",
        channel_types=[discord.ChannelType.text],
        row=1
    )
    async def select_channel(self, interaction: discord.Interaction, select: ui.ChannelSelect):
        self.selected_channel = select.values[0] if select.values else None
        self.update_preview()
        await interaction.response.edit_message(embed=self.preview_embed, view=self)

    @ui.button(label="Send", style=discord.ButtonStyle.success, row=2)
    async def send_embed(self, interaction: discord.Interaction, button: ui.Button):
        if not self.selected_channel:
            await interaction.response.send_message(
                "Please select a channel first!",
                ephemeral=True
            )
            return

        final_embed = discord.Embed(
            title=self.embed_title,
            description=self.embed_desc,
            color=discord.Color.blue()
        )

        try:
            await self.selected_channel.send(embed=final_embed)
            await interaction.response.edit_message(content="Sent!", embed=None, view=None)
        except discord.Forbidden:
            await interaction.response.send_message(
                "No permission in that channel!",
                ephemeral=True
            )

@bot.tree.command(
    name="kick",
    description="Kick a user from the server"
)
async def kick(interaction: discord.Interaction, user: discord.User, reason: str = "No reason provided"):
    if not interaction.user.guild_permissions.kick_members:
        await interaction.response.send_message("You do not have permission to kick members.", ephemeral=True)
        return

    if user == interaction.user:
        await interaction.response.send_message("You cannot kick yourself.", ephemeral=True)
        return

    await interaction.response.send_message(f"{user.mention} has been kicked.", ephemeral=True)
    await user.kick(reason=reason)



@bot.tree.command(
    name="ban",
    description="Ban a user from the server"
)
async def ban(interaction: discord.Interaction, user: discord.User, reason: str = "No reason provided"):
    if not interaction.user.guild_permissions.ban_members:
        await interaction.response.send_message("You do not have permission to ban members.", ephemeral=True)
        return

    if user == interaction.user:
        await interaction.response.send_message("You cannot ban yourself.", ephemeral=True)
        return

    if not interaction.guild.me.guild_permissions.ban_members:
        await interaction.response.send_message("I do not have permission to ban members.", ephemeral=True)
        return

    if user.top_role >= interaction.guild.me.top_role:
        await interaction.response.send_message("This user's role is equal to my role and higher than my role so i cannot ban this member.", ephemeral=True)

    await interaction.response.send_message(f"{user.mention} has been banned.", ephemeral=True)
    await user.ban(reason=reason)


@bot.tree.command(
    name="unban",
    description="Unban a user from the server"
)
async def unban(interaction: discord.Interaction, user: discord.User):
    if not interaction.user.guild_permissions.ban_members:
        await interaction.response.send_message("You do not have permission to unban members.", ephemeral=True)
        return

    banned_users = await interaction.guild.bans()
    banned_user = discord.utils.get(banned_users, user=user)

    if banned_user is None:
        await interaction.response.send_message(f"{user.mention} is not banned.", ephemeral=True)
        return

    await interaction.response.send_message(f"{user.mention} has been unbanned.", ephemeral=True)
    await interaction.guild.unban(user)



@bot.command()
async def kick(ctx, member: discord.Member, *, reason=None):
    if not ctx.author.guild_permissions.kick_members:
        await ctx.send(f'{ctx.author.mention},You do not have permission to kick members.', delete_after=10)
        return

    if not ctx.guild.me.guild_permissions.kick_members:
        await ctx.send("i do not have permission to kick members.", delete_after=10 )
        return

    if member.top_role >= ctx.guild.me.top_role:
        await ctx.send(f"{ctx.author.mention},I cannot kick this member because their role is higher than or equal to my top role.", delete_after=10)

        await member.kick(reason=reason)
        await ctx.send(f'User {member} has been kicked.')
   

@bot.command()
async def ping(ctx):  
    await ctx.send("Pong!")




@bot.command()
async def ban(ctx, member: discord.Member, *, reason=None):
    if not ctx.author.guild_permissions.ban_members:
        await ctx.send(f'{ctx.author.mention},You do not have permission to ban this member.', delete_after=10)
        return

    if not ctx.guild.me.guild_permissions.ban_members:
       await ctx.send("I do not have permission to ban members.", delete_after=10)
       return

    if member.top_role >= ctx.guild.me.top_role:
        await ctx.send(f"{ctx.author.mention},I cannot ban this member because their role is higher than or equal to my top role.", delete_after=10)
        return
    
    try:
        await member.ban(reason=reason)
        await ctx.send(f'User {member} has been banned.')

    except discord.Forbidden:
        await ctx.send(f"{ctx.author.mention},I do not have permission to ban this member.", delete_after=10)

    except discord.HTTPException:
        await ctx.send("An error occurred while trying to ban this member.", delete_after=10)

    
       

    

def build_help_embed(
    user: discord.User | discord.Member,
    bot_user: discord.User
) -> discord.Embed:
    guild_emojis = {
        emoji.name.casefold(): str(emoji)
        for emoji in user.guild.emojis
        if emoji.available
    } if isinstance(user, discord.Member) else {}

    def help_emoji(name: str, fallback: str) -> str:
        return guild_emojis.get(name.casefold(), fallback)

    embed = discord.Embed(
        title=f"{help_emoji('RNX_s_pinkstar', '✨')} Help Menu",
        color=discord.Color.red()
    )

    # Basic Information
    basic_info = (
        f"> {help_emoji('rnx_hastag', '⌨️')} **Prefix:** `D`\n"
        f"> {help_emoji('op', '👤')} **Badge:** Normy\n"
        f"> {help_emoji('black_dot', '🐧')} **Premium:** Timed"
    )

    embed.add_field(
        name="Basic Info:",
        value=basic_info,
        inline=False
    )

    # Available Modules
    modules = (
        f"{help_emoji('delhi', '🛡️')} **Moderation**\n"
        f"{help_emoji('op', '❓')} **Dmisc**\n"
        f"{help_emoji('black_dot', '⚙️')} **Utility**\n"
        f"{help_emoji('RNX_s_pinkstar', '🧩')} **Custom Addons**\n"
        f"{help_emoji('delhi', '⚡')} **Slash Commands**\n"
        f"{help_emoji('rnx_hastag', '📜')} **Changelog**"
    )

    embed.add_field(
        name="Modules:",
        value=modules,
        inline=False
    )

    # Important Links
    links = (
        "[Invite Me](https://discord.com/oauth2/authorize?client_id=1554173325717151926&permissions=8&integration_type=0&scope=bot) | [Support Server](https://discord.gg/trAjccpNq3)\n"
        "[Website](https://discord.com)"
    )

    embed.add_field(
        name="Links:",
        value=links,
        inline=False
    )

    # Bot Thumbnail
    if bot_user.display_avatar:
        embed.set_thumbnail(
            url=bot_user.display_avatar.url
        )

    # Footer
    embed.set_footer(
        text=f"Requested by {user.name}",
        icon_url=(
            user.display_avatar.url
            if user.display_avatar
            else None
        )
    )

    return embed

class HelpDropdown(discord.ui.Select):
    def __init__(self, author_id):
        self.author_id = author_id

        options = [
            discord.SelectOption(
                label="Main Menu",
                description="Return to the main menu",
                value="main",
                emoji="↩️"
            ),
            discord.SelectOption(
                label="Esports",
                description="Esports management commands",
                value="esports",
                emoji="🎮"
            ),
            discord.SelectOption(
                label="Moderation",
                description="Server moderation tools",
                value="moderation",
                emoji="🛡️"
            ),
            discord.SelectOption(
                label="Utility",
                description="Utility commands",
                value="utility",
                emoji="⚙️"
            )
        ]

        super().__init__(
            placeholder="Select a module...",
            min_values=1,
            max_values=1,
            options=options
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "This menu is only available to the command user.",
                ephemeral=True
            )
            return

        value = self.values[0]

        if value == "main":
            embed = build_help_embed(interaction.user, bot.user)

        elif value == "esports":
            embed = discord.Embed(
                title="🎮 Esports :",
                description=(
                    "`slotcheck`, `smanager`, `tourney`, "
                    "`idp`, `scrims`, `regformat`"
                ),
                color=discord.Color.red()
            )
            embed.add_field(
                name="Extras :",
                value="Tournament and scrim management tools.",
                inline=False
            )

        elif value == "moderation":
            embed = discord.Embed(
                title="🛡️ Moderation :",
                description=(
                    "`clear`, `kick`, `ban`, `unban`, `lock`, "
                    "`unlock`, `hide`, `unhide`, `mute`, "
                    "`unmute`, `warn`"
                ),
                color=discord.Color.red()
            )
            embed.add_field(
                name="Extras :",
                value=(
                    "> **clear** - Delete messages\n"
                    "> **lock** - Lock a channel\n"
                    "> **hide** - Hide a channel\n"
                    "> **ban / kick** - Remove a user\n"
                    "> **warn** - Give a warning"
                ),
                inline=False
            )

        elif value == "utility":
            embed = discord.Embed(
                title="⚙️ Utility :",
                description=(
                    "`ping`, `stats`, `userinfo`, "
                    "`serverinfo`, `botinfo`"
                ),
                color=discord.Color.red()
            )
            embed.add_field(
                name="Extras :",
                value="Commands for bot and server information.",
                inline=False
            )
        else:
            embed = build_help_embed(interaction.user, bot.user)

        await interaction.response.edit_message(embed=embed)

class HelpView(discord.ui.View):
    def __init__(self, author_id):
        super().__init__(timeout=120)
        self.add_item(HelpDropdown(author_id))





# Prefix command: Dhelp
@bot.command(name="help")
async def prefix_help(ctx: commands.Context):
    embed = build_help_embed(ctx.author, bot.user)
    view = HelpView(ctx.author.id)
    await ctx.send(embed=embed, view=view)


def can_use_dm_broadcast(member: discord.Member) -> bool:
    if member.guild.owner_id == member.id:
        return True
    if member.guild_permissions.administrator:
        return True
    if any(role.permissions.administrator for role in member.roles):
        return True
    return False


class DmAllButtonView(discord.ui.View):
    def __init__(self, author: discord.Member):
        super().__init__(timeout=180)
        self.author = author

    @discord.ui.button(label="DM ALL", style=discord.ButtonStyle.danger)
    async def dm_all(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user != self.author:
            await interaction.response.send_message(
                "Only the command user can use this button.",
                ephemeral=True
            )
            return

        await interaction.response.send_modal(DmBroadcastModal(self.author))


class DmBroadcastModal(discord.ui.Modal, title="Send DM to Everyone"):
    def __init__(self, author: discord.Member, guild: discord.Guild | None = None):
        super().__init__()
        self.author = author
        self.guild = guild
        self.message = discord.ui.TextInput(
            label="Message",
            style=discord.TextStyle.paragraph,
            placeholder="Type the message to send to all members...",
            max_length=2000,
            required=True
        )
        self.add_item(self.message)

    async def on_submit(self, interaction: discord.Interaction):
        text = self.message.value.strip()
        if not text:
            await interaction.response.send_message(
                "Message cannot be empty.",
                ephemeral=True
            )
            return

        view = ConfirmBroadcastView(self.author, text, self.guild)
        await interaction.response.send_message(
            "Are you sure you want to send this message to all server members?",
            view=view,
            ephemeral=True
        )


class ConfirmBroadcastView(discord.ui.View):
    def __init__(self, author: discord.Member, message: str, guild: discord.Guild | None = None):
        super().__init__(timeout=60)
        self.author = author
        self.message = message
        self.guild = guild

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user != self.author:
            await interaction.response.send_message(
                "Only the command user can confirm this action.",
                ephemeral=True
            )
            return

        guild = self.guild or interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        sent = 0
        failed = 0

        members = list(guild.members)
        if not members:
            members = [m async for m in guild.fetch_members(limit=None)]

        recipients = [m for m in members if not m.bot and m != self.author]

        for member in recipients:
            try:
                await member.send(self.message)
                sent += 1
            except (discord.Forbidden, discord.HTTPException):
                failed += 1

        if not self.author.bot:
            try:
                await self.author.send(self.message)
                sent += 1
            except (discord.Forbidden, discord.HTTPException):
                failed += 1

        await interaction.followup.send(
            f"DM broadcast completed. Sent to {sent} members. Failed: {failed}.",
            ephemeral=True
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user != self.author:
            await interaction.response.send_message(
                "Only the command user can cancel this action.",
                ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send("DM broadcast cancelled.", ephemeral=True)


@bot.command(name="dm")
@commands.check(can_use_dm_broadcast)
async def dm_broadcast(ctx: commands.Context):
    if ctx.guild is None:
        await ctx.send("This command can only be used in a server.")
        return

    view = DmAllButtonView(ctx.author)
    await ctx.send(
        "Click the button below to send a DM to all members in this server.",
        view=view
    )


@dm_broadcast.error
async def dm_broadcast_error(ctx: commands.Context, error):
    if isinstance(error, commands.CheckFailure):
        await ctx.send("Only admins or server owners can use this command.", delete_after=10)
        return
    raise error


@bot.tree.command(name="ddm", description="Send a DM to all members in the server")
async def slash_dm_broadcast(interaction: discord.Interaction):
    if interaction.guild is None:
        await interaction.response.send_message(
            "This command can only be used in a server.",
            ephemeral=True
        )
        return

    if not can_use_dm_broadcast(interaction.user):
        await interaction.response.send_message(
            "Only admins or server owners can use this command.",
            ephemeral=True
        )
        return

    await interaction.response.send_modal(DmBroadcastModal(interaction.user, interaction.guild))


# Slash command: /help
@bot.tree.command(
    name="help",
    description="Domestic help menu"
)
async def slash_help(interaction: discord.Interaction):
    embed = build_help_embed(
        interaction.user,
        bot.user
    )

    view = HelpView(interaction.user.id)
    await interaction.response.send_message(embed=embed, view=view)



bot.run(config.DISCORD_TOKEN)
