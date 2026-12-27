"""Fail-closed configuration and authorization (no Discord dependency)."""
from dataclasses import dataclass
import os
import re

ROOMS = ("General", "BitcoinZ Project (BP)", "Z Foundation (ZF)", "Marketing (MG)")

def snowflake(raw):
    if not re.fullmatch(r"[1-9][0-9]{16,19}", raw or ""):
        raise ValueError("Invalid Discord ID")
    value = int(raw)
    if value >= 2**64:
        raise ValueError("Invalid Discord ID")
    return value

def id_list(raw):
    return frozenset(snowflake(v.strip()) for v in raw.split(",") if v.strip())

@dataclass(frozen=True)
class Config:
    application_id: int
    guild_id: int | None
    channel_ids: frozenset[int]
    user_ids: frozenset[int]

    @classmethod
    def read(cls, env=None):
        env = os.environ if env is None else env
        guild = env.get("DISCORD_GUILD_ID", "").strip()
        return cls(snowflake(env.get("DISCORD_APPLICATION_ID", "")),
                   snowflake(guild) if guild else None,
                   id_list(env.get("DISCORD_CHANNEL_IDS", "")),
                   id_list(env.get("DISCORD_USER_IDS", "")))

    @property
    def configured(self):
        return bool(self.guild_id and self.channel_ids and self.user_ids)

    def allows(self, guild_id, channel_id, user_id):
        return bool(self.configured and guild_id == self.guild_id
                    and channel_id in self.channel_ids and user_id in self.user_ids)
