# ecommerce-ticket-triage

电商售后工单分流。导入客户消息 Excel，完成分类、信息提取和回复起草，经人工审核后导出。

## 功能

- 六类工单：物流、质量、退换货、价格、发票、其他。
- 提取订单号、商品、优先级、问题摘要和客户诉求。
- 支持规则演示和 OpenAI 兼容模型。
- 审核操作：确认、修改、退回，保存操作记录。
- 导出确认回复、全部工单和运行信息。

技术栈：Python、openpyxl、标准库 HTTP 服务。

## 启动

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m ticket_triage demo
```

默认在本机8765端口打开审核台，内置12条模拟工单。

## 使用

Excel 必须包含“客户消息”列，可附“工单编号”“渠道”“订单号（可选）”。

```powershell
.\.venv\Scripts\python.exe -m ticket_triage run --input data/sample_tickets.xlsx --provider mock
```

接入模型时，复制 `.env.example` 为 `.env`，填写 `LLM_API_KEY`、`LLM_API_BASE`、`LLM_MODEL`，更新 `config/store_policy.md`，将参数改为 `--provider openai`。

全部工单审核完成后可导出。回复由人工发送。

## 测试

47项自动化测试通过；另用32条新增合成工单完成64次真实模型调用，验证待审核禁止导出，并发现无依据的回复说明与优先级偏差。这些是本地开发测试，不代表线上准确率。

仓库保留测试代码与合成演示数据，不包含测试报告、原始模型输出和审核操作记录。目前仅本人自测。
