> For the complete documentation index, see [llms.txt](https://docs.giwa.io/llms.txt). Markdown versions of documentation pages are available by appending `.md` to page URLs; this page is available as [Markdown](https://docs.giwa.io/giwa-chain/en/giwa-ecosystem/giwa-yeonjang/cli.md). Agents can also search and read this documentation through its [MCP server](https://docs.giwa.io/~gitbook/mcp).

# CLI

The giwa command for working with the GIWA chain from your terminal.

`@giwa-io/cli` provides the `giwa` command for your terminal. From everyday tasks like checking balances and sending funds to diagnosing transactions and verifying Dojang attestations, each takes a single command. Add `--json`, and scripts and AI agents can read the result as is.

```bash
npm install -g @giwa-io/cli
```

## Commands at a glance

| Command                                           | What it does                                                                                                                                                                       |
| ------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `giwa account create` / `import`                  | Creates a new private key (`create`) or shows the address of a key you have (`import`). Accounts aren't stored, so pass the key with `--key` on every write command                |
| `giwa balance <address>`                          | Checks the ETH balance. Use `--token <token address>` to see an ERC-20 balance                                                                                                     |
| `giwa token info <token>`                         | Looks up token information by address or name                                                                                                                                      |
| `giwa transfer eth` / `erc20`                     | Sends ETH or ERC-20 tokens                                                                                                                                                         |
| `giwa tx get <hash>`                              | Looks up a transaction and shows the called function and token movements in readable form                                                                                          |
| `giwa tx diagnose <hash>`                         | Lays out why a transaction failed and suggests a fix                                                                                                                               |
| `giwa contract read` / `write`                    | Reads from or calls a contract, using a function signature or automatic ABI lookup (`--auto-resolve`). Include `returns (...)` in the signature                                    |
| `giwa dojang verify` / `balance` / `code`         | Checks Dojang verification                                                                                                                                                         |
| `giwa dojang attesters`                           | Lists registered Dojang issuers                                                                                                                                                    |
| `giwa dojang attest address` / `balance` / `code` | Issues Dojang attestations (for accounts with issuer permission)                                                                                                                   |
| `giwa fund policy` / `budget` / `request`         | Lets an agent receive funds within a policy registered on a human's wallet. See [Use with AI Agents](https://docs.giwa.io/giwa-chain/en/giwa-ecosystem/giwa-yeonjang/ai-agents.md) |

Every command supports `--help` for options and examples. All options and output formats are in the [CLI command reference](https://github.com/giwa-io/giwa-yeonjang/blob/main/references/cli-commands.md).

## Common options

Every command runs on the GIWA testnet (Sepolia) by default. Only the testnet is supported for now, so there's no option for choosing a network.

| Option           | Description                                                                                                                                                                                                  |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `--json`         | Prints the result as JSON. Put it right after `giwa` (`giwa --json balance ...`)                                                                                                                             |
| `--key @key.txt` | Reads the private key from a file. You can also pass it in the `GIWA_PRIVATE_KEY` environment variable. A key typed directly on the command line stays in your shell history                                 |
| `--rpc <URL>`    | Uses a different RPC node on the GIWA testnet. You can also set it with the `GIWA_RPC_URL` environment variable                                                                                              |
| `--preconf`      | Uses the Flashblocks endpoint to get results in about 200ms, and bases lookups on state that isn't in a block yet. It's off by default because of rate limits. You can also turn it on with `GIWA_PRECONF=1` |

{% hint style="info" %}
The default RPC is the public RPC provided by GIWA. It's rate-limited, so it isn't suitable for services that send many requests. For steady use, point `--rpc` to an RPC from a [node provider](https://docs.giwa.io/giwa-chain/en/tools/node-providers.md).
{% endhint %}

## JSON output

With `--json`, success and failure always come back in the same shape.

```json
{ "ok": true, "result": { "address": "0x7099...79C8", "balance": "0", "formatted": "0" } }
```

```json
{ "ok": false, "error": { "code": "TRANSFER_FAILED", "message": "ETH transfer failed: The total cost ... exceeds the balance of the account." } }
```

* Check `ok` first, and if it failed, decide what to do next from `error.code`. Depending on the error, `error.details` carries extra information such as the transaction hash.
* Large numbers such as amounts and block numbers come back as strings.
* On failure, the exit code is non-zero, so you can chain commands with `set -e` or `&&` in scripts.

The full list of error codes is in the [error code reference](https://github.com/giwa-io/giwa-yeonjang/blob/main/references/error-codes.md).

## Reading transaction results <a href="#reading-results" id="reading-results"></a>

GIWA reports results through [Flashblocks](https://docs.giwa.io/giwa-chain/en/network-information/flashblocks.md) before the block is built. So results of transfers and contract calls come with an `inclusion` field that tells you how far the result has progressed.

| `inclusion`    | Meaning                                                                           | How to use it                                                                                                     |
| -------------- | --------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `preconfirmed` | Preconfirmed by the sequencer but not yet in a block. The result can still change | Use it only to show progress                                                                                      |
| `sealed`       | Included in an L2 block. Not yet finalized on L1 (`safe`, `finalized`)            | Use it for display or to move on to the next step. For crediting deposits or settlement, wait for `safe` or later |
| `pending`      | Not in a block yet (only from `tx get`)                                           | Query again shortly                                                                                               |
| `unknown`      | The result came back, but whether it's in a block couldn't be confirmed           | Check again with `giwa tx get`. Don't send it again                                                               |

{% hint style="info" %}
To check whether a block is `safe`, see whether the block number from viem's `getBlock({ blockTag: 'safe' })` is greater than or equal to the transaction's block number.
{% endhint %}

If the error code is `TX_NOT_CONFIRMED`, the transaction has already been sent, but its result couldn't be confirmed. **Don't send it again.** Doing so can execute the same transfer twice. Check the hash in `error.details.hash` with `giwa tx get`.

---

# Agent Instructions
This documentation is published with GitBook. GitBook is the documentation platform designed so that both humans and AI agents can read, navigate, and reason over technical content effectively. Learn more at gitbook.com.

## Querying This Documentation
If you need additional information that is not directly available in this page, you can query the documentation by asking a question.

Perform an HTTP GET request on the following URL with the `ask` and `goal` query parameters:

```
GET https://docs.giwa.io/giwa-chain/en/giwa-ecosystem/giwa-yeonjang/cli.md?ask=<question>&goal=<user_goal>
```

`ask` is the immediate question: it should be specific, self-contained, and written in natural language.
`goal` is what the user is ultimately trying to achieve, the reason they need the answer. Sharing it helps GitBook give you a better, more relevant answer. A goal is most helpful when it describes the outcome the user wants rather than restating the question. For example, with `ask=how do I create an API token`, a goal like `automate deployments from our CI pipeline` lets GitBook tailor the answer to that use case.

The response will contain a direct answer to the question and relevant excerpts and sources from the documentation.

Use this mechanism when the answer is not explicitly present in the current page, you need clarification or additional context, or you want to retrieve related documentation sections.
