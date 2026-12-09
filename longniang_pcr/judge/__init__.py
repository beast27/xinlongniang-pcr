"""判断模块：编队、选人、选遗物、印记、事件都问它；它只通过模拟接入问 PCRCalculator，不碰屏幕。"""
from longniang_pcr.judge.answers import BATTLE_CN, GENERIC_CN, Choice, TeamAnswer
from longniang_pcr.judge.judge import Judge, JudgeDown, NormalTeamTimeout

__all__ = ["BATTLE_CN", "GENERIC_CN", "Choice", "Judge", "JudgeDown", "NormalTeamTimeout", "TeamAnswer"]
