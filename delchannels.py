import asyncio
import time
import discord
from discord.ext import commands

TOKEN = input("Bot token: ").strip()
GUILD_ID = int(input("Guild ID: ").strip())
REQ_PER_SEC = 45
MAX_RETRIES = 2

intents = discord.Intents.all()
bot = commands.Bot(command_prefix="$", intents=intents)


class RateLimiter:
    def __init__(self, rate: int):
        self.interval = 1.0 / rate
        self._lock = asyncio.Lock()
        self._next_time = 0.0
        self._pause_until = 0.0
        
    async def acquire(self):
        async with self._lock:
            now = time.monotonic()
            if now < self._pause_until:
                await asyncio.sleep(self._pause_until - now)
                now = time.monotonic()
                
            slot = max(now, self._next_time)
            self._next_time = slot + self.interval
            if slot > now:
                await asyncio.sleep(slot - now)
                
    async def backoff(self, retry_after: float):
        async with self._lock:
            target = time.monotonic() + max(retry_after, 0.5)
            if target > self._pause_until:
                self._pause_until = target
                
                
class ConfirmView(discord.ui.LayoutView):
    def __init__(self, author_id: int, normal: list, cats: list, report_channel):
        super().__init__(timeout=30)
        self.author_id = author_id
        self.normal = normal
        self.cats = cats
        self.report_channel = report_channel
        self.confirmed = False
        
        amount = len(normal) + len(cats)
        
        self.confirm_btn = discord.ui.Button(
            label="Confirm",
            style=discord.ButtonStyle.secondary,
        )
        self.confirm_btn.callback = self.on_confirm
        
        self.cancel_btn = discord.ui.Button(
            label="Cancel",
            style=discord.ButtonStyle.secondary,
        )
        self.cancel_btn.callback = self.on_cancel
        
        row = discord.ui.ActionRow()
        row.add_item(self.confirm_btn)
        row.add_item(self.cancel_btn)
        
        self.container = discord.ui.Container(
            discord.ui.TextDisplay(f"### Delete {amount} channels?"),
            row,
        )
        self.add_item(self.container)
        
    def _lock_buttons(self):
        self.confirm_btn.disabled = True
        self.cancel_btn.disabled = True
        
    async def on_confirm(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            return await interaction.response.defer()
            
        self.confirmed = True
        self._lock_buttons()
        await interaction.response.edit_message(view=self)
        self.stop()
        
        asyncio.create_task(run_delete_all(self.report_channel, self.normal, self.cats))
        await interaction.followup.send("Processing...", ephemeral=True)
        
    async def on_cancel(self, interaction: discord.Interaction):
        if interaction.user.id != self.author_id:
            return await interaction.response.defer()
            
        self._lock_buttons()
        await interaction.response.edit_message(view=self)
        self.stop()
        await interaction.followup.send("Cancelled", ephemeral=True)
        
    async def on_timeout(self):
        if self.confirmed:
            return
        self._lock_buttons()
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass
                
                
@bot.command()
@commands.has_permissions(administrator=True)
async def delchannels(ctx):
    if ctx.guild.id != GUILD_ID:
        return
        
    channels = await ctx.guild.fetch_channels()
    if not channels:
        return await ctx.reply("Guild has no channels")
        
    normal = [c for c in channels if c.type != discord.ChannelType.category]
    cats = [c for c in channels if c.type == discord.ChannelType.category]
    
    view = ConfirmView(ctx.author.id, normal, cats, ctx.channel)
    view.message = await ctx.send(view=view)
    
    
async def delete_with_limit(ch, limiter: RateLimiter, max_retries: int = MAX_RETRIES):
    attempts = 0
    while True:
        await limiter.acquire()
        try:
            await ch.delete()
            return True
        except discord.NotFound:
            return True
        except discord.RateLimited as e:
            await limiter.backoff(e.retry_after)
            await asyncio.sleep(e.retry_after)
        except discord.HTTPException as e:
            if e.status == 429:
                retry_after = float(e.response.headers.get("Retry-After", 1.5)) if e.response else 1.5
                await limiter.backoff(retry_after)
                await asyncio.sleep(retry_after)
                continue
                
            attempts += 1
            if attempts > max_retries:
                return False
            await asyncio.sleep(0.5 * attempts)
            
            
async def run_delete_all(report_channel, normal, cats):
    limiter = RateLimiter(REQ_PER_SEC)
    
    ok_normal = sum(await asyncio.gather(*(delete_with_limit(c, limiter) for c in normal)))
    ok_cats = sum(await asyncio.gather(*(delete_with_limit(c, limiter) for c in cats)))
    
    total = len(normal) + len(cats)
    ok = ok_normal + ok_cats
    
    if ok < total:
        try:
            await report_channel.send(f"Done | Deleted {ok}/{total} channels")
        except discord.HTTPException:
            pass
            
            
bot.run(TOKEN)
