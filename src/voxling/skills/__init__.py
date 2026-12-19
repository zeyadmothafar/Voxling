"""Background skills: things Voxling does directly, without driving the screen.

See ``base.py`` for the contract. Each module in this package registers its
skills with ``base.register`` when imported; ``load_all()`` imports them all.
"""
from .base import REGISTRY, Risk, Skill, SkillContext, SkillResult, get, groups, load_all, register

__all__ = ["REGISTRY", "Risk", "Skill", "SkillContext", "SkillResult", "get", "groups", "load_all", "register"]
