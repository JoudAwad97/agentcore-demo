# AgentCore Demo - Customer Support Agent

A customer support agent built with [AWS AgentCore](https://aws.amazon.com/bedrock/agentcore/), featuring short-term and long-term memory, tool use via MCP Gateway, and observability.

## Project Structure

```
agentcore-demo/
├── agent/
│   ├── agent.py                    # Main agent (runtime, memory, tools, MCP)
│   ├── .bedrock_agentcore.yaml     # AgentCore deployment config
│   ├── Dockerfile                  # Container image for deployment
│   └── requirements.txt            # Python dependencies
├── lambda/
│   ├── handler.py                  # Order lookup Lambda function
│   ├── tool_schema.json            # MCP tool schema for lookupOrder
│   └── requirements.txt
└── README.md
```

## Prerequisites

- **AWS Account** with [AgentCore access](https://aws.amazon.com/bedrock/agentcore/) enabled
- **AWS CLI v2** configured with credentials that have access to Bedrock and AgentCore
- **Python 3.12+**
- **[uv](https://docs.astral.sh/uv/)** (fast Python package manager)

### Required AWS Services

The agent connects to several AWS services at runtime. You must provision these before running locally:

| Service | Purpose | How to Set Up |
|---------|---------|---------------|
| **Amazon Bedrock** | LLM inference (Claude Sonnet) | Enable model access in the [Bedrock console](https://console.aws.amazon.com/bedrock/) for `us.anthropic.claude-sonnet-4-6` in `us-east-2` |
| **AgentCore Memory** | Short-term + long-term conversation memory | Create a memory instance via the AgentCore console or CLI |
| **AgentCore Gateway** | MCP tool routing to Lambda functions | Create a gateway and register tool targets |
| **AWS Lambda** | Order lookup tool backend | Deploy `lambda/handler.py` (see [Deploy the Lambda](#4-deploy-the-order-lookup-lambda-optional)) |

## Running Locally

### 1. Install uv

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### 2. Configure AWS Credentials

```bash
aws configure
# Set region to: us-east-2

# Verify Bedrock access
aws bedrock list-foundation-models \
  --region us-east-2 \
  --query "modelSummaries[?contains(modelId, 'claude')]" \
  --output table
```

### 3. Install Dependencies

```bash
cd agentcore-demo

# Create virtual environment and install packages
uv venv
source .venv/bin/activate   # On Windows: .venv\Scripts\activate
uv pip install -r agent/requirements.txt
```

### 4. Update Configuration

Before running, update the hardcoded IDs in `agent/agent.py` to match your AWS resources:

```python
# agent/agent.py — update these values:

MODEL_ID = "us.anthropic.claude-sonnet-4-6"               # Bedrock model ID
MEMORY_ID = "your_memory_id_here"                          # AgentCore Memory instance ID
PREFERENCES_MEMORY_ID = "your_preferences_strategy_id"     # Long-term memory strategy
SUMMARIZATION_MEMORY_ID = "your_summarization_strategy_id" # Long-term memory strategy
GATEWAY_URL = "https://your-gateway-url.gateway.bedrock-agentcore.us-east-2.amazonaws.com/mcp"
```

### 5. Run the Agent

```bash
cd agent
python agent.py
```

The agent starts an HTTP server on **port 8080**.

### 6. Test with curl

In a separate terminal:

```bash
# Basic question
curl -s -X POST http://localhost:8080/invocations \
  -H "Content-Type: application/json" \
  -d '{"prompt": "What is your return policy?"}' | python3 -m json.tool

# With session ID (enables memory across turns)
curl -s -X POST http://localhost:8080/invocations \
  -H "Content-Type: application/json" \
  -d '{"prompt": "My name is Alice", "session_id": "session-123"}'

curl -s -X POST http://localhost:8080/invocations \
  -H "Content-Type: application/json" \
  -d '{"prompt": "What is my name?", "session_id": "session-123"}'

# Order lookup (requires Gateway + Lambda to be deployed)
curl -s -X POST http://localhost:8080/invocations \
  -H "Content-Type: application/json" \
  -d '{"prompt": "Check the status of order ORD-12345", "session_id": "demo-1"}'
```

### 7. Run with AgentCore CLI (Alternative)

The AgentCore CLI provides a local runtime that mirrors the cloud environment:

```bash
# Install the CLI
uv tool install agentcore-cli

# Run locally (reads .bedrock_agentcore.yaml)
cd agent
agentcore local run

# Invoke via CLI
agentcore local invoke --input '{"prompt": "What is your return policy?"}'
```

### 8. Run with Docker (Alternative)

```bash
cd agent
docker build -t agentcore-demo .
docker run -p 8080:8080 \
  -e AWS_ACCESS_KEY_ID \
  -e AWS_SECRET_ACCESS_KEY \
  -e AWS_SESSION_TOKEN \
  -e AWS_DEFAULT_REGION=us-east-2 \
  agentcore-demo
```

Then test with the same curl commands from step 6.

## Deploy the Order Lookup Lambda (Optional)

The agent can call a `lookupOrder` tool via MCP Gateway. To enable this:

```bash
cd lambda
zip function.zip handler.py

aws lambda create-function \
  --function-name order-lookup \
  --runtime python3.12 \
  --handler handler.lambda_handler \
  --role arn:aws:iam::YOUR_ACCOUNT_ID:role/lambda-basic-role \
  --zip-file fileb://function.zip \
  --region us-east-2
```

Then register it as a Gateway target:

```bash
agentcore gateway create \
  --name shopwave-gateway \
  --tool-name lookupOrder \
  --lambda-arn arn:aws:lambda:us-east-2:YOUR_ACCOUNT_ID:function:order-lookup

agentcore gateway associate \
  --gateway-name shopwave-gateway \
  --agent-name customer-support-agent
```

## Deploy to AWS

```bash
cd agent

# Deploy
agentcore deploy \
  --name customer-support-agent \
  --config .bedrock_agentcore.yaml \
  --region us-east-2

# Check status
agentcore status --name customer-support-agent --region us-east-2

# Invoke the deployed agent
agentcore invoke \
  --name customer-support-agent \
  --region us-east-2 \
  --input '{"prompt": "Hello! What is your return policy?"}'

# Tail logs
agentcore logs --name customer-support-agent --tail
```

## How It Works

### Architecture

```
User Request
     │
     ▼
┌──────────────┐     ┌──────────────────┐     ┌─────────────┐
│  AgentCore   │────▶│  Amazon Bedrock   │     │  AgentCore  │
│  Runtime     │◀────│  (Claude Sonnet)  │     │  Memory     │
│  (agent.py)  │     └──────────────────┘     │  (STM+LTM)  │
│              │─────────────────────────────▶│             │
│              │◀────────────────────────────│             │
│              │     ┌──────────────────┐     └─────────────┘
│              │────▶│  AgentCore       │
│              │◀────│  Gateway (MCP)   │
└──────────────┘     │    │             │
                     │    ▼             │
                     │  AWS Lambda      │
                     │  (order lookup)  │
                     └──────────────────┘
```

### Request Flow

1. User sends a message to `POST /invocations`
2. Agent loads **short-term memory** (last 5 conversation turns for the session)
3. Agent loads **long-term memory** (conversation summaries + user preferences via semantic search)
4. Agent connects to **AgentCore Gateway** via MCP and discovers available tools
5. Message + tools + memory context are sent to **Claude on Bedrock**
6. If Claude requests a tool call, the agent executes it via MCP and loops back to step 5
7. Final response is returned and the conversation turn is saved to memory

### Key Concepts

- **MCP (Model Context Protocol)**: Open protocol for AI tool integration. The agent connects to one Gateway URL that routes to all registered tools.
- **Short-term memory**: Session-scoped conversation history. Same `session_id` = agent remembers prior turns.
- **Long-term memory**: Cross-session semantic search. AgentCore automatically extracts summaries and user preferences from conversations.
- **Agentic loop**: Claude can call tools iteratively until it has enough information to respond.

## Testing Order IDs

Any order ID works (the Lambda generates random order data), but these are good for demos:

| Order ID | Example Status |
|----------|---------------|
| ORD-12345 | Random (processing/shipped/delivered) |
| ORD-67890 | Random |
| ORD-11111 | Random |
