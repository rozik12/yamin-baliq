"""Ленивая загрузка тяжёлых модулей (matplotlib, pandas): бот стартует с малым расходом памяти, графики и Excel подгружаются при первом использовании."""
import importlib


class Lazy:
    def __init__(self, name):
        self.__dict__["_name"] = name
        self.__dict__["_mod"] = None

    def _load(self):
        if self._mod is None:
            self.__dict__["_mod"] = importlib.import_module(self._name)
        return self._mod

    def __getattr__(self, item):
        return getattr(self._load(), item)
