## **更新版本号:** 1.0.0 

**更新时间:** 2026-10-05 00:33:21 

**作者:** Jackie 

**更新类型[BUGFIXED, FEATURE]:** FEATRUE 

**更新内容:** 



## **更新版本号:** 1.1.0 

**更新时间:** 2026-10-05 00:33:21 

**作者:** Jackie 

**更新类型[BUGFIXED, FEATURE]:** FEATRUE 

**更新内容:** 
1. 新增 detect_config

## **更新版本号:** 1.2.0 

**更新时间:** 2026-10-05 00:33:21 

**作者:** Jackie 

**更新类型[BUGFIXED, FEATURE]:** FEATRUE 

**更新内容:** 
1. 新增 dll 根目录设置功能


## **更新版本号:** 1.2.1

**更新时间:** 

**作者:** Jackie 

**更新类型[BUGFIXED, FEATURE]:** FEATRUE 

**更新内容:** 
1. 取消zlg.py ZCAN_SUPPORT_DEVICES 内容


## **更新版本号:** 1.3.0

**更新时间:** 2026-12-17 17:19:39

**作者:** Jackie 

**更新类型[BUGFIXED, FEATURE]:** FEATRUE 

**更新内容:** 
1. 新增 layer 层, 添加 Channel 和 UpperLayer 功能
    1. Channel 主要负责 device 的探测和收发
    2. UpperLayer 负责收和发, 开始和停止


## **更新版本号:** 1.4.0

**更新时间:** 2026-12-26

**作者:** Jackie

**更新类型[BUGFIXED, FEATURE]:** FEATURE

**更新内容:**
1. Channel.new 支持指定 bus_config 与 channel_index 创建通道实例
    1. bus_config 必须来自 available_bus_configs
    2. 可指定通道索引将指定配置配对到对应通道
2. Channel 稳定性与性能优化
    1. stop() 改用 Event + join 等待接收线程退出, 修复忙等占 CPU 及潜在卡死问题
    2. 接收线程改用阻塞式 recv(timeout=0.05), 降低空闲 CPU 占用
    3. 修复接收线程启停竞态、异常退出状态未更新、uplayer 并发修改等问题
    4. 高频收发路径日志改为惰性格式化, 避免无谓的字符串构造
    5. UpperLayer 接收队列改为有界 Queue(maxsize=1000), 满队列时告警并丢弃
    6. 修正 ChannelState 与 available_bus_configs 拼写, 并导出 BusConfig


## **更新版本号:** 1.5.0

**更新时间:** 2026-12-26

**作者:** Jackie

**更新类型[BUGFIXED, FEATURE]:** FEATURE

**更新内容:**
1. 新增 Channel.delete 删除通道方法, 与 new 对称
    1. 支持按通道索引或 Channel 实例删除
    2. 删除时停止通道、注销 UpperLayer 并释放通道槽位与 bus_config 绑定