import discord
from discord.ext import commands, tasks
from discord import app_commands
import json
import os
from datetime import datetime, timezone

# ══════════════════════════════════════════
#  NAČTENÍ KONFIGURACE
# ══════════════════════════════════════════

CONFIG_FILE = "config.json"

def load_config() -> dict:
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def save_config(config: dict):
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)

DATA_FILE = "data.json"

def load_data() -> dict:
    if not os.path.exists(DATA_FILE):
        return {}
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def save_data(data: dict):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def get_player(data: dict, user_id: int) -> dict:
    uid = str(user_id)
    if uid not in data:
        data[uid] = {"inventory": {}, "streak": 0, "warning_streak": 0}
    return data[uid]

# ══════════════════════════════════════════
#  BOT SETUP
# ══════════════════════════════════════════

intents = discord.Intents.default()
intents.members = True
bot = commands.Bot(command_prefix="!", intents=intents)

# ══════════════════════════════════════════
#  VÝPOČET DENNÍHO PŘÍJMU
# ══════════════════════════════════════════

def calculate_daily(member: discord.Member, player: dict, config: dict) -> dict:
    """Vrátí slovník {surovina: čistá_změna} po všech výpočtech."""
    roles_config = config.get("roles", {})
    consumption_config = config.get("consumption", {})
    inv = player["inventory"]

    totals = {}

    # 1. Projdi všechny Discord role hráče
    member_role_names = {r.name for r in member.roles}
    modifier = 1.0

    for role_name, role_data in roles_config.items():
        if role_name not in member_role_names:
            continue

        # Modifier (aplikujeme na konci)
        if "modifier" in role_data:
            modifier *= role_data["modifier"]

        # Income
        for resource, amount in role_data.get("income", {}).items():
            totals[resource] = totals.get(resource, 0) + amount

        # Outcome
        for resource, amount in role_data.get("outcome", {}).items():
            totals[resource] = totals.get(resource, 0) - amount

    # 2. Aplikuj modifier na všechny kladné hodnoty (příjmy)
    for resource in totals:
        if totals[resource] > 0:
            totals[resource] = int(totals[resource] * modifier)

    # 3. Spotřeba itemů z inventáře (vojáci, koně, obyvatelé...)
    for item, cost in consumption_config.items():
        item_count = inv.get(item, 0)
        if item_count <= 0:
            continue
        for resource, per_unit in cost.items():
            totals[resource] = totals.get(resource, 0) - (item_count * per_unit)

    return totals

# ══════════════════════════════════════════
#  TASK: automatická denní výplata
# ══════════════════════════════════════════

@tasks.loop(hours=1)
async def daily_income():
    config = load_config()
    now = datetime.now(timezone.utc)
    if now.hour != config.get("income_hour", 20):
        return

    guild = bot.get_guild(config["guild_id"])
    if not guild:
        return

    income_channel_id = config.get("channels", {}).get("income")
    warning_channel_id = config.get("channels", {}).get("warnings")
    income_channel = guild.get_channel(income_channel_id) if income_channel_id else None
    warning_channel = guild.get_channel(warning_channel_id) if warning_channel_id else None

    data = load_data()

    for member in guild.members:
        if member.bot:
            continue

        player = get_player(data, member.id)
        inv = player["inventory"]
        changes = calculate_daily(member, player, config)

        if not changes:
            continue

        # Zjisti zda je výsledek záporný pro jakoukoli surovinu
        has_deficit = False
        for resource, delta in changes.items():
            new_val = inv.get(resource, 0) + delta
            if new_val < 0:
                has_deficit = True
            inv[resource] = max(0, new_val)

        # Streak a varování
        if has_deficit:
            player["warning_streak"] = player.get("warning_streak", 0) + 1
            player["streak"] = 0
        else:
            player["warning_streak"] = 0
            player["streak"] = player.get("streak", 0) + 1

        # Embed výplaty
        if income_channel:
            embed = discord.Embed(
                title="⚗️ Denní výplata surovin",
                description=f"{member.mention}",
                color=0xC9A84C
            )
            for resource, delta in changes.items():
                sign = "+" if delta >= 0 else ""
                total = inv.get(resource, 0)
                embed.add_field(name=resource, value=f"{sign}{delta} *(zásoby: {total})*", inline=True)
            embed.add_field(name="🔥 Série", value=f"{player['streak']} dní", inline=True)
            embed.set_footer(text=f"{now.strftime('%d. %m. %Y')}")
            await income_channel.send(embed=embed)

        # Varování / hladomor
        if has_deficit and warning_channel:
            streak_w = player["warning_streak"]
            if streak_w >= 3:
                embed_w = discord.Embed(
                    title="☠️ HLADOMOR",
                    description=f"{member.mention} — tvé zásoby jídla jsou kriticky nízké již {streak_w} dní v řadě! Lid trpí hladem!",
                    color=0x8B0000
                )
            else:
                embed_w = discord.Embed(
                    title="⚠️ Nedostatek surovin",
                    description=f"{member.mention} — nemáš dost surovin pro pokrytí výdajů! ({streak_w}/3 varování)",
                    color=0xD4622A
                )
            await warning_channel.send(embed=embed_w)

    save_data(data)
    print(f"[{now.strftime('%Y-%m-%d %H:%M')} UTC] Výplata dokončena.")

@daily_income.before_loop
async def before_daily():
    await bot.wait_until_ready()

# ══════════════════════════════════════════
#  PŘÍKAZY PRO HRÁČE
# ══════════════════════════════════════════

@bot.tree.command(name="suroviny", description="Zobrazí inventář surovin.")
@app_commands.describe(hrac="Admin: inventář jiného hráče")
async def cmd_suroviny(interaction: discord.Interaction, hrac: discord.Member = None):
    config = load_config()
    target = hrac if hrac else interaction.user
    if hrac and not interaction.user.guild_permissions.administrator:
        await interaction.response.send_message("❌ Pouze admin.", ephemeral=True)
        return

    data = load_data()
    player = get_player(data, target.id)
    inv = player["inventory"]

    embed = discord.Embed(title=f"🎒 Inventář — {target.display_name}", color=0x7EB8C9)
    if not inv:
        embed.description = "Inventář je prázdný."
    else:
        for resource, amount in inv.items():
            embed.add_field(name=resource, value=str(amount), inline=True)

    await interaction.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name="shop", description="Zobrazí obchod.")
async def cmd_shop(interaction: discord.Interaction):
    config = load_config()
    shop = config.get("shop", {})
    embed = discord.Embed(title="🏪 Obchod", description="Použij `/koupit [předmět]`.", color=0xD4622A)
    if not shop:
        embed.description = "Obchod je prázdný."
    else:
        for item, cost in shop.items():
            cost_str = ", ".join(f"{res}: {amt}" for res, amt in cost.items())
            embed.add_field(name=item, value=cost_str, inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name="koupit", description="Nakoupit předmět ze shopu.")
@app_commands.describe(predmet="Název předmětu")
async def cmd_koupit(interaction: discord.Interaction, predmet: str):
    config = load_config()
    shop = config.get("shop", {})
    if predmet not in shop:
        await interaction.response.send_message(f"❌ Předmět **{predmet}** neexistuje. Viz `/shop`.", ephemeral=True)
        return

    cost = shop[predmet]
    data = load_data()
    player = get_player(data, interaction.user.id)
    inv = player["inventory"]

    for resource, amount in cost.items():
        if inv.get(resource, 0) < amount:
            await interaction.response.send_message(
                f"❌ Nemáš dost: {resource} ×{amount} (máš: {inv.get(resource, 0)})", ephemeral=True
            )
            return

    for resource, amount in cost.items():
        inv[resource] -= amount

    save_data(data)
    cost_str = ", ".join(f"{res} ×{amt}" for res, amt in cost.items())
    await interaction.response.send_message(f"✅ Koupil jsi **{predmet}** za {cost_str}!")

@bot.command(name="pay")
async def cmd_pay(ctx, arg1: str, arg2, arg3: int = None):
    """
    !pay surovina množství
    !pay @hráč surovina množství
    """
    data = load_data()

    # Zjisti zda je arg1 mention
    if ctx.message.mentions:
        target = ctx.message.mentions[0]
        surovina = arg2
        mnozstvi = arg3
        if mnozstvi is None:
            await ctx.send("❌ Použití: `!pay @hráč surovina množství`")
            return
    else:
        target = None
        surovina = arg1
        mnozstvi = int(arg2)

    sender = get_player(data, ctx.author.id)
    if sender["inventory"].get(surovina, 0) < mnozstvi:
        await ctx.send(f"❌ Nemáš dost: {surovina} ×{mnozstvi} (máš: {sender['inventory'].get(surovina, 0)})")
        return

    sender["inventory"][surovina] -= mnozstvi

    if target:
        receiver = get_player(data, target.id)
        receiver["inventory"][surovina] = receiver["inventory"].get(surovina, 0) + mnozstvi
        save_data(data)
        await ctx.send(f"✅ {ctx.author.mention} → {target.mention}: {surovina} ×{mnozstvi}")
    else:
        save_data(data)
        await ctx.send(f"✅ {ctx.author.mention} odečetl {surovina} ×{mnozstvi} ze svého inventáře.")

# ══════════════════════════════════════════
#  ADMIN PŘÍKAZY — ROLE
# ══════════════════════════════════════════

@bot.tree.command(name="role-pridat", description="[Admin] Přidá nebo upraví income/outcome suroviny pro roli.")
@app_commands.describe(nazev="Název Discord role", surovina="Název suroviny", mnozstvi="Množství", typ="income nebo outcome")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_role_pridat(interaction: discord.Interaction, nazev: str, surovina: str, mnozstvi: int, typ: str):
    if typ not in ("income", "outcome"):
        await interaction.response.send_message("❌ Typ musí být `income` nebo `outcome`.", ephemeral=True)
        return
    config = load_config()
    config.setdefault("roles", {}).setdefault(nazev, {}).setdefault(typ, {})[surovina] = mnozstvi
    save_config(config)
    await interaction.response.send_message(f"✅ Role **{nazev}**: {typ} {surovina} = {mnozstvi}", ephemeral=True)

@bot.tree.command(name="role-modifier", description="[Admin] Nastaví modifier pro roli (např. 0.70 = -30%).")
@app_commands.describe(nazev="Název Discord role", hodnota="Hodnota modifieru (např. 0.70)")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_role_modifier(interaction: discord.Interaction, nazev: str, hodnota: float):
    config = load_config()
    config.setdefault("roles", {}).setdefault(nazev, {})["modifier"] = hodnota
    save_config(config)
    await interaction.response.send_message(f"✅ Role **{nazev}**: modifier = {hodnota}", ephemeral=True)

@bot.tree.command(name="role-smazat", description="[Admin] Smaže celou roli z konfigurace.")
@app_commands.describe(nazev="Název Discord role")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_role_smazat(interaction: discord.Interaction, nazev: str):
    config = load_config()
    if nazev in config.get("roles", {}):
        del config["roles"][nazev]
        save_config(config)
        await interaction.response.send_message(f"✅ Role **{nazev}** smazána.", ephemeral=True)
    else:
        await interaction.response.send_message(f"❌ Role **{nazev}** nenalezena.", ephemeral=True)

# ══════════════════════════════════════════
#  ADMIN PŘÍKAZY — SHOP
# ══════════════════════════════════════════

@bot.tree.command(name="shop-pridat", description="[Admin] Přidá nebo upraví cenu předmětu v shopu.")
@app_commands.describe(predmet="Název předmětu", surovina="Název suroviny", mnozstvi="Cena v dané surovině")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_shop_pridat(interaction: discord.Interaction, predmet: str, surovina: str, mnozstvi: int):
    config = load_config()
    config.setdefault("shop", {}).setdefault(predmet, {})[surovina] = mnozstvi
    save_config(config)
    await interaction.response.send_message(f"✅ Shop: **{predmet}** — {surovina} ×{mnozstvi}", ephemeral=True)

@bot.tree.command(name="shop-smazat", description="[Admin] Smaže předmět ze shopu.")
@app_commands.describe(predmet="Název předmětu")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_shop_smazat(interaction: discord.Interaction, predmet: str):
    config = load_config()
    if predmet in config.get("shop", {}):
        del config["shop"][predmet]
        save_config(config)
        await interaction.response.send_message(f"✅ Předmět **{predmet}** smazán.", ephemeral=True)
    else:
        await interaction.response.send_message(f"❌ Předmět **{predmet}** nenalezen.", ephemeral=True)

# ══════════════════════════════════════════
#  ADMIN PŘÍKAZY — SPOTŘEBA ITEMŮ
# ══════════════════════════════════════════

@bot.tree.command(name="spotreba-pridat", description="[Admin] Nastaví spotřebu itemu (např. Voják spotřebuje 1 Zlaťák/den).")
@app_commands.describe(item="Název itemu v inventáři", surovina="Co spotřebovává", mnozstvi="Kolik za kus za den")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_spotreba_pridat(interaction: discord.Interaction, item: str, surovina: str, mnozstvi: int):
    config = load_config()
    config.setdefault("consumption", {}).setdefault(item, {})[surovina] = mnozstvi
    save_config(config)
    await interaction.response.send_message(f"✅ Spotřeba: každý **{item}** odebírá {surovina} ×{mnozstvi}/den", ephemeral=True)

@bot.tree.command(name="spotreba-smazat", description="[Admin] Smaže spotřebu itemu.")
@app_commands.describe(item="Název itemu")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_spotreba_smazat(interaction: discord.Interaction, item: str):
    config = load_config()
    if item in config.get("consumption", {}):
        del config["consumption"][item]
        save_config(config)
        await interaction.response.send_message(f"✅ Spotřeba **{item}** smazána.", ephemeral=True)
    else:
        await interaction.response.send_message(f"❌ Item **{item}** nenalezen.", ephemeral=True)

# ══════════════════════════════════════════
#  ADMIN PŘÍKAZY — KANÁLY
# ══════════════════════════════════════════

@bot.tree.command(name="kanal-vyplata", description="[Admin] Nastaví kanál pro denní výplaty.")
@app_commands.describe(kanal="Cílový kanál")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_kanal_vyplata(interaction: discord.Interaction, kanal: discord.TextChannel):
    config = load_config()
    config.setdefault("channels", {})["income"] = kanal.id
    save_config(config)
    await interaction.response.send_message(f"✅ Kanál výplat nastaven na {kanal.mention}", ephemeral=True)

@bot.tree.command(name="kanal-varovani", description="[Admin] Nastaví kanál pro varování a hladomory.")
@app_commands.describe(kanal="Cílový kanál")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_kanal_varovani(interaction: discord.Interaction, kanal: discord.TextChannel):
    config = load_config()
    config.setdefault("channels", {})["warnings"] = kanal.id
    save_config(config)
    await interaction.response.send_message(f"✅ Kanál varování nastaven na {kanal.mention}", ephemeral=True)

# ══════════════════════════════════════════
#  ADMIN PŘÍKAZY — RUČNÍ ÚPRAVY
# ══════════════════════════════════════════

@bot.tree.command(name="dat", description="[Admin] Přidá nebo odebere surovinu hráči.")
@app_commands.describe(hrac="Cílový hráč", surovina="Název suroviny", mnozstvi="Kladné = přidat, záporné = odebrat")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_dat(interaction: discord.Interaction, hrac: discord.Member, surovina: str, mnozstvi: int):
    data = load_data()
    player = get_player(data, hrac.id)
    player["inventory"][surovina] = max(0, player["inventory"].get(surovina, 0) + mnozstvi)
    save_data(data)
    sign = "+" if mnozstvi >= 0 else ""
    await interaction.response.send_message(
        f"✅ **{hrac.display_name}**: {surovina} {sign}{mnozstvi} (zásoby: {player['inventory'][surovina]})",
        ephemeral=True
    )

@bot.tree.command(name="vsichni-pridat", description="[Admin] Přidá surovinu všem hráčům.")
@app_commands.describe(surovina="Název suroviny", mnozstvi="Množství")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_vsichni_pridat(interaction: discord.Interaction, surovina: str, mnozstvi: int):
    config = load_config()
    guild = bot.get_guild(config["guild_id"])
    data = load_data()
    count = 0
    for member in guild.members:
        if member.bot:
            continue
        player = get_player(data, member.id)
        player["inventory"][surovina] = player["inventory"].get(surovina, 0) + mnozstvi
        count += 1
    save_data(data)
    await interaction.response.send_message(f"✅ Přidáno {surovina} ×{mnozstvi} všem {count} hráčům.", ephemeral=True)

@bot.tree.command(name="vsichni-odebrat", description="[Admin] Odebere surovinu všem hráčům.")
@app_commands.describe(surovina="Název suroviny", mnozstvi="Množství")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_vsichni_odebrat(interaction: discord.Interaction, surovina: str, mnozstvi: int):
    config = load_config()
    guild = bot.get_guild(config["guild_id"])
    data = load_data()
    count = 0
    for member in guild.members:
        if member.bot:
            continue
        player = get_player(data, member.id)
        player["inventory"][surovina] = max(0, player["inventory"].get(surovina, 0) - mnozstvi)
        count += 1
    save_data(data)
    await interaction.response.send_message(f"✅ Odebráno {surovina} ×{mnozstvi} všem {count} hráčům.", ephemeral=True)

@bot.tree.command(name="role-vsichni-pridat", description="[Admin] Přidá surovinu všem hráčům s danou rolí.")
@app_commands.describe(role="Discord role", surovina="Název suroviny", mnozstvi="Množství")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_role_vsichni_pridat(interaction: discord.Interaction, role: discord.Role, surovina: str, mnozstvi: int):
    data = load_data()
    count = 0
    for member in role.members:
        if member.bot:
            continue
        player = get_player(data, member.id)
        player["inventory"][surovina] = player["inventory"].get(surovina, 0) + mnozstvi
        count += 1
    save_data(data)
    await interaction.response.send_message(f"✅ Přidáno {surovina} ×{mnozstvi} všem {count} hráčům s rolí **{role.name}**.", ephemeral=True)

@bot.tree.command(name="role-vsichni-odebrat", description="[Admin] Odebere surovinu všem hráčům s danou rolí.")
@app_commands.describe(role="Discord role", surovina="Název suroviny", mnozstvi="Množství")
@app_commands.checks.has_permissions(administrator=True)
async def cmd_role_vsichni_odebrat(interaction: discord.Interaction, role: discord.Role, surovina: str, mnozstvi: int):
    data = load_data()
    count = 0
    for member in role.members:
        if member.bot:
            continue
        player = get_player(data, member.id)
        player["inventory"][surovina] = max(0, player["inventory"].get(surovina, 0) - mnozstvi)
        count += 1
    save_data(data)
    await interaction.response.send_message(f"✅ Odebráno {surovina} ×{mnozstvi} všem {count} hráčům s rolí **{role.name}**.", ephemeral=True)

# ══════════════════════════════════════════
#  START
# ══════════════════════════════════════════

@bot.event
async def on_ready():
    config = load_config()
    await bot.tree.sync(guild=discord.Object(id=config["guild_id"]))
    daily_income.start()
    print(f"✅ Bot přihlášen jako {bot.user} | Výplata každý den v {config.get('income_hour', 20)}:00 UTC")

bot.run(load_config()["token"])
