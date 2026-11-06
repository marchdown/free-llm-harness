# Onboarding

## 1. Prerequisites
- Python 3.9+
- OpenRouter API key

## 2. First-time setup
```bash
cd free-llm-harness
scripts/bootstrap.sh
./harness init --config config/default.json
```

## 3. Add key safely
```bash
printf '%s\n' 'sk-or-v1-REPLACE_ME' > OPENROUTER_API_KEY
chmod 600 OPENROUTER_API_KEY
```

## 4. Preflight checks
```bash
./harness validate --config config/default.json --key-file OPENROUTER_API_KEY
```

If validation fails, fix exactly what it reports and rerun validation.

## 5. Run benchmark
```bash
./harness plan dry-run --config config/default.json
./harness run --config config/default.json --key-file OPENROUTER_API_KEY
```

## 6. Safe operating defaults
- Keep `retries.max_attempts` between `4` and `8`
- Keep `retries.retry_budget_seconds` <= `120`
- Keep `tool_loop.max_iterations` <= `8`
- Keep key in file, not shell history
