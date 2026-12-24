import importlib
import os
import sys
from typing import Dict
import pkgutil
from prompts.base_template.base_op import PromptObjectGen

sys.path.append(os.path.dirname(os.path.abspath(__file__)))


class PromptPackageRegistry:
    def __init__(self):
        self._packages: Dict[str, object] = {}

    def register(self, package_object: PromptObjectGen):
        for type_id in package_object.type_ids:
            self._packages[type_id] = package_object

    def get(self, type_id: str):
        if type_id not in self._packages:
            return None

        return self._packages[type_id]

    def list_packages(self):
        return list(self._packages.items())


prompt_registry = PromptPackageRegistry()

__all__ = []
current_dir = os.path.dirname(__file__)

# 动态导入所有以"qa"开头的子包
for _, name, is_pkg in pkgutil.iter_modules([current_dir]):
    if is_pkg and name.startswith('qa'):
        try:
            full_module_name = f"{__package__}.{name}"
            if full_module_name not in sys.modules:
                module = importlib.import_module(f'.{name}', __package__)
            else:
                module = importlib.reload(sys.modules[full_module_name])

            globals()[name] = module
            __all__.append(name)
        except ImportError as e:
            print(f"Warning: Failed to import {name}: {e}")



