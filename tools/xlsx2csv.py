import chardet
import pandas as pd

if __name__ == "__main__":
    input_file = "../avl_origin/营销质检600条-1103.xlsx"
    output_file = "../avl_origin/营销质检600条-1103-市级.csv"

    # 使用检测到的编码读取文件
    df = pd.read_excel(input_file, sheet_name="市级")
    print("文件读取成功")

    # 保存为utf-8编码的csv文件
    df.to_csv(output_file, encoding='utf-8', index=False)

