import os
from tools.utils import abs_import


class PromptObjectGen:
    def __init__(self, package_path):
        self.pkg_path = os.path.dirname(os.path.abspath(package_path))
        self.module_path = os.path.join(os.path.dirname(os.path.abspath(package_path)), "prompt.py")
        self.module_name = os.path.basename(self.pkg_path)
        self.my_module = abs_import(self.module_name, self.module_path)

        self.type_ids = self.my_module.type_ids
        self.sys_prompt = self.my_module.sys_prompt
        self.prompt_args = self.my_module.prompt_args
        self.QaInput = self.my_module.QaInput
        self.QaOutput = self.my_module.QaOutput

    def get_user_prompt(self, qa_input):
        extracted_args = {}
        for arg_name in self.prompt_args:
            if hasattr(qa_input, arg_name):
                extracted_args[arg_name] = getattr(qa_input, arg_name)
            else:
                extracted_args[arg_name] = ""

        return self.my_module.user_prompt_template.substitute(**extracted_args)

    def get_spec_info(self, spec_key_name):
        return self.my_module.__dict__[spec_key_name]

