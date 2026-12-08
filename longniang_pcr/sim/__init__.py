"""模拟接入：找到并启动 PCRCalculator 的模拟程序、拼请求、批量发送、读结果、缓存、读游戏资料。判断模块只通过这里模拟。"""
from longniang_pcr.sim.gamedata import GameData, Quest
from longniang_pcr.sim.request import Battle, Outcome
from longniang_pcr.sim.simulator import OFF, PREPARING, READY, SimDown, SimNet, Simulator, SimStatus, cn_time_text

__all__ = ["Battle", "GameData", "OFF", "Outcome", "PREPARING", "Quest", "READY", "SimDown", "SimNet", "SimStatus", "Simulator",
           "cn_time_text"]
