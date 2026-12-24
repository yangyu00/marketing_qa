程序名：sa_model_znyx_zj_data_ds
表名：sa_keyun_intelligent_quality_inspection_model
更新方式：日累计，最大30天
更新时间：每日下午更新昨日数据，2025-11-07号更新op_time=2025-11-06的数据

CREATE TABLE sa_keyun_intelligent_quality_inspection_model 
(
    -- 基础信息字段
    type INT COMMENT '质检类型。营销规范质检：101省级-呼入，102省级-外呼，103省级-瞬时，104市级-外呼，105市级-营服；是否推荐政策质检：201省级-呼入，202省级-专席',
    op_time DATE COMMENT '通话日期',
	product_no VARCHAR(20) COMMENT '用户号码',
	city_name VARCHAR(20) COMMENT '地市名称',
    flow_num VARCHAR(200) COMMENT '通话流水号',
    seat_text LONGTEXT COMMENT '坐席文本',
    user_test LONGTEXT COMMENT '用户文本',
    -- 插入质检结果
    result_time TIMESTAMP NULL COMMENT '质检完成时间',
    -- 营销质检类结果字段（101-105类型使用）
    res_1 INT COMMENT '模组升档未告知原资费',
    res_2 INT COMMENT '携转类关键信息（未提醒违约金）',
    res_3 INT COMMENT '二次确认不规范（模糊办理）',
    res_4 INT COMMENT '未告知流量使用优先级',
    res_5 INT COMMENT '违规营销（老人）-瞬时',
    res_6 INT COMMENT '未告知新套餐原价资费-瞬时',
    res_7 INT COMMENT '辱骂客户/服务禁语',
    res_8 INT COMMENT '升级投诉未提单',
    res_9 INT COMMENT '未告知原套餐停办',
    res_10 INT COMMENT '瞬时推诿客户（服务场景）',
    res_11 INT COMMENT '预约回访',
    
    -- 政策推荐类结果字段（202类型使用）
    res_12 INT COMMENT '话务员是否推荐业务',
    
    -- 预留字段（未来扩展使用）
    res_13 INT COMMENT '预留字段13',
    res_14 INT COMMENT '预留字段14',
    res_15 INT COMMENT '预留字段15',
    res_16 INT COMMENT '预留字段16',
    res_17 INT COMMENT '预留字段17',
    res_18 INT COMMENT '预留字段18',
    res_19 INT COMMENT '预留字段19',
    res_20 INT COMMENT '预留字段20',
    res_21 INT COMMENT '预留字段21',
    res_22 INT COMMENT '预留字段22',
    res_23 INT COMMENT '预留字段23',
    res_24 INT COMMENT '预留字段24',
    res_25 INT COMMENT '预留字段25',
    res_26 INT COMMENT '预留字段26',
    res_27 INT COMMENT '预留字段27',
    res_28 INT COMMENT '预留字段28',
    res_29 INT COMMENT '预留字段29',
    res_30 INT COMMENT '预留字段30'
    
) distributed by ('flow_num') COMMENT '智能质检模型接口表-用于存储通话质检结果数据';
