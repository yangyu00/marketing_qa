def read_large_fixed_field_csv(file_path, num_fields=10, sep='\t', chunksize=1000):
    """
    生成器方式读取大文件，正确处理字段内的换行符
    注意：第一列不能存在换行符

    Parameters:
    -----------
    file_path : str
        文件路径
    num_fields : int
        每行期望的字段数量
    sep : str
        字段分隔符
    chunksize : int
        每次yield的行数

    Yields:
    -------
    list
        包含 chunksize 行的列表，每行是一个包含 num_fields 个字段的列表
    """
    buffer = []
    current_row_parts = []  # 当前正在构建的行的部分
    collected_fields = 0  # 当前已收集的字段数

    with open(file_path, 'r', encoding='utf-8') as f:
        for line in f:
            # 移除行尾换行符，但保留字段内的换行符
            line = line.rstrip('\n')

            if not line:  # 跳过空行
                continue

            # 分割当前行
            parts = line.split(sep)

            if not current_row_parts:
                # 开始新行
                current_row_parts = parts
                collected_fields = len(parts)
            else:
                # 合并到当前行：将新行的第一个部分添加到上一行的最后一个字段
                # 最后一列存在换行符
                if current_row_parts and len(parts) == 1:
                    current_row_parts[-1] = current_row_parts[-1] + '\n' + parts[0]
                # 中间列存在换行符
                elif collected_fields < num_fields and len(parts) < num_fields:
                    current_row_parts[-1] = current_row_parts[-1] + '\n' + parts[0]
                    current_row_parts.extend(parts[1:])
                else:
                    current_row_parts.extend(parts)

                collected_fields = len(current_row_parts)

            # 检查是否收集了足够字段
            while collected_fields > num_fields:
                # 提取完整的一行
                complete_row = current_row_parts[:num_fields]
                buffer.append(complete_row)

                current_row_parts = current_row_parts[num_fields:]
                collected_fields = len(current_row_parts)

                # 检查缓冲区是否已满
                if len(buffer) >= chunksize:
                    yield buffer
                    buffer = []

            if len(buffer) >= chunksize:
                yield buffer
                buffer = []

        # 处理缓冲区中剩余的数据
        if buffer:
            yield buffer
            buffer = []

        # 处理最后完整行
        if current_row_parts and len(current_row_parts) >= num_fields:
            # 最后可能还有完整行
            while len(current_row_parts) >= num_fields:
                buffer.append(current_row_parts[:num_fields])
                current_row_parts = current_row_parts[num_fields:]

            if buffer:
                yield buffer

        # 警告：如果还有剩余数据，说明文件格式有问题
        if current_row_parts:
            print(f"警告: 文件末尾有 {len(current_row_parts)} 个不完整字段被丢弃")

