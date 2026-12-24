import os

# scheduler配置
scheduler_config = {
    "UPDATE_HOUR": 1,  # 每天1点开始处理文件
    "UPDATE_MINUTE": 5,
    "UPDATE_SECOND": 0,
    "UPDATE_DAY_OF_MONTH": None,
    "DELAY_SECOND": 300
}


# 业务配置
QA_config = {
    "TYPE_IDS": ['101', '102', '103', '104', '105', '201', '301', '302', '401'],
    "BATCH_SIZE": 2,
    "ERROR_RETRIES": 2
}


# SFTP配置
file_config = {
    "INTERVAL_DAY": 0,
    "INPUT_PREFIX": "F09243",
    "OUTPUT_PREFIX_CSV": "WA0296",
    "LOCAL_INPUT_DIR": os.path.join(os.path.dirname(os.path.abspath(__file__)), "avl_origin"),
    "LOCAL_OUTPUT_DIR": os.path.join(os.path.dirname(os.path.abspath(__file__)), "output"),
    "REMOTE_INPUT_DIR": "/ftpdata2/data_reverse/wangsi",
    "REMOTE_OUTPUT_DIR": "/ftpdata2/data_reverse/wangsi",
    "FILE_MAIN_SUFFIX": "AVL",
    "INTERVAL_SECONDS": 600,
    "RETRY_TIMES": 120
}


sftp_connect_config = {
    "SFTP_HOSTNAME": "134.80.199.252",
    "SFTP_USERNAME": "wangsi",
    "SFTP_PORT": 22,
    "SFTP_PASSWORD": "W_s173O"
}

# MySQL配置
mysql_config = {
    "MYSQL_HOST": "134.84.22.223",
    "MYSQL_USER": "root",
    "MYSQL_PORT": 16308,
    "MYSQL_PASSWORD": "123456",
    "MYSQL_DB": "marketing_qa",
    "MYSQL_CHARSET": "utf8mb4"
}


# LLM配置
# llm_config = {
#     "BASE_URL": "http://134.84.255.13:23471/v1/chat/completions",
#     "MODEL_NAME": "Qwen2_5_32B_Instruct",
#     "MODEL_KEY": "sk--eAzNvn_n7UrCvUZPIn5IA"
# }

# llm_config = {
#     "BASE_URL": "http://134.84.255.13:23471/v1/chat/completions",
#     "MODEL_NAME": "bigdata-deepseek-32B",
#     "MODEL_KEY": "sk-kQaM92wioSWg0KRB_Da-mw"
# }

llm_config = {
    "BASE_URL": "http://134.84.255.13:23471/v1/chat/completions",
    "MODEL_NAME": "cxy-deepseek-v3-0324",
    "MODEL_KEY": "sk-PxwP10Ndr_vJZ-s2sbTE2A"
}

# llm_config = {
#     "BASE_URL": "http://134.84.255.13:23471/v1/chat/completions",
#     "MODEL_NAME": "Qwen2.5-32B",
#     "MODEL_KEY": "sk-sW6O8bgXxGReJdcaIuGbwg"
# }


# 服务启动命令
# docker run -d -it --net=host --name=marketing_qa -e TZ=Asia/Shanghai
# -v /app/yangyu/marketing_qa:/home/marketing_qa aicrm:v2 python /home/marketing_qa/main.py

# docker run -d --name mysql-yy -e MYSQL_ROOT_PASSWORD=123456 -e TZ=Aisa/Shanghai -p 16308:3306
# -v /app/yangyu/data/mysql/conf:/etc/mysql/conf.d -v /app/yangyu/data/mysql/data:/var/lib/mysql
# -v /app/yangyu/data/mysql/logs:/var/log/mysql mysql:8.0
