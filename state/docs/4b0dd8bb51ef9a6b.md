> For the complete documentation index, see [llms.txt](https://docs.giwa.io/llms.txt). Markdown versions of documentation pages are available by appending `.md` to page URLs; this page is available as [Markdown](https://docs.giwa.io/giwa-chain/en/giwa-ecosystem/giwa-yeonjang/use-cases.md). Agents can also search and read this documentation through its [MCP server](https://docs.giwa.io/~gitbook/mcp).

# Use Cases

How to use GIWA Yeonjang in situations you often run into during development.

GIWA Yeonjang isn't a framework you have to follow from start to finish. It's a set of tools you reach for when you need them. Below are situations you often run into while building on GIWA, and how to handle each one with GIWA Yeonjang.

## Find out why a transaction failed

> "My transaction failed, and I can't tell why."

Block explorers often show only that a transaction failed, not why. Pass the transaction hash to `giwa tx diagnose`, and it lays out the cause and, for known errors, suggests a fix.

```bash
giwa tx diagnose <tx hash>
```

Here is part of the output.

```
  🔍 Diagnosis
  failure:          out-of-gas
  reason:           out of gas

  ⛽ Gas Analysis
  gas used:         120000 / 120000 (100.00%)
  gas price:        0.001000314 gwei
  L1 data fee:      0.000000000000000215 ETH
  total cost:       0.000000120037680215 ETH

  🌳 Execution Trace
  CALL   0xfe4b...e83e  (gas: 120000)
    ↩ revert: out of gas
    ...

  💡 Suggestion
  Transaction ran out of gas (used 100.00% of 120000 gas limit). Increase the gas limit (at most 16777216 per transaction).
```

Here's how to read it.

* **Diagnosis**: The failure type (revert, out of gas, and so on) and the reason. Error messages, custom errors, and Panic codes left by the contract are decoded too.
* **Gas Analysis**: Gas used, gas price, L1 data fee, and total cost.
* **Execution Trace**: A call tree showing which contract call it stopped in. It may be empty if the public RPC limits trace requests. Try again later, or use `--rpc` to point to a node that supports tracing.
* **Suggestion**: What to do next.

{% hint style="info" %}
In code, the SDK's `diagnoseTransaction` returns the same result. You can plug it into your monitoring tools, for example to attach the cause to failure alerts.
{% endhint %}

## Read a contract without an ABI

> "I just want to check a value on this contract, but tracking down the ABI file is a hassle."

If you know the function signature, you can call it right away. Always include `returns (...)` in the signature. Without it, the result comes back empty.

```bash
giwa contract read <contract address> "balanceOf(address) view returns (uint256)" <address to query>
```

If you don't know the signature either, add `--auto-resolve`. It finds the verified ABI on the block explorer and calls the function by name alone. Looking up a transaction (`giwa tx get`) works the same way, showing the called function, its arguments, and token movements in readable form.

```bash
giwa contract read <contract address> balanceOf <address to query> --auto-resolve
```

## Let only verified users participate

> "Bot wallets flood our events and airdrops. I want only real, verified users to receive them."

[Dojang](https://docs.giwa.io/giwa-chain/en/giwa-ecosystem/dojang.md) is an onchain attestation that issuers such as Upbit grant to wallet addresses that have completed KYC. When you take sign-ups, first check whether the address has been verified.

```bash
giwa dojang verify <wallet address> --attester upbit
```

```
address: 0x...
attester: 0xd99b42e778498aa3c9c1f6a012359130252780511687a35982e8e52735453034
verified: true
```

In your service backend, run the same check with the SDK.

{% code title="check.ts" lineNumbers="true" %}

```typescript
import { createPublicClient, http, type Chain } from 'viem';
import { giwaSepolia } from 'viem/chains';
import { isVerifiedAddress, DOJANG_ATTESTER_IDS } from '@giwa-io/core';

// This is read-only, so use a read-only client without a private key
const chain: Chain = giwaSepolia;
const readClient = { publicClient: createPublicClient({ chain, transport: http() }), chain };

const verified = await isVerifiedAddress(readClient, {
  address: '0x70997970C51812dc3A010C7d01b50e0d17dc79C8',
  attesterId: DOJANG_ATTESTER_IDS.UPBIT_KOREA,
});
```

{% endcode %}

{% hint style="info" %}
Test Dojang attestations issued from the [GIWA Playground](https://docs.giwa.io/giwa-chain/en/get-started/giwa-playground.md) must be checked against the `testnet-faucet` issuer, not `upbit`. In the SDK, use `DOJANG_ATTESTER_IDS.TESTNET_FAUCET`.
{% endhint %}

## Send to a list, one by one

> "I need to send test ETH to everyone who joined our test."

With `--json`, results come back in a form programs can read easily, so you can wire them straight into shell scripts. The script below sends to each address and amount in `recipients.txt` one at a time, and stops right there if something goes wrong. It requires [jq](https://jqlang.org).

{% code title="recipients.txt" %}

```
0x70997970C51812dc3A010C7d01b50e0d17dc79C8 0.001
0x3C44CdDdB6a900fa2b585dd299e03d12FA4293BC 0.002
```

{% endcode %}

{% code title="airdrop.sh" lineNumbers="true" %}

```bash
while read -r to amount; do
  out=$(giwa --json transfer eth --to "$to" --amount "$amount" --key @key.txt)
  if [ "$(echo "$out" | jq -r .ok)" = "true" ]; then
    echo "$to $(echo "$out" | jq -r .result.hash)"
  else
    echo "$to stopped: $(echo "$out" | jq -r .error.code) $(echo "$out" | jq -r '.error.details.hash // empty')"
    break
  fi
done < recipients.txt
```

{% endcode %}

{% hint style="warning" %}
If the error code is `TX_NOT_CONFIRMED`, a transaction has already been sent but its result couldn't be confirmed. Don't send it again. Check the printed hash (`error.details.hash`) with `giwa tx get` before you continue. For details, see [Reading transaction results](https://docs.giwa.io/giwa-chain/en/giwa-ecosystem/giwa-yeonjang/cli.md#reading-results).
{% endhint %}

## Have users sign with their own wallets in a web dApp

> "I want users of our web service to sign with their own wallets, like MetaMask."

When you connect a browser wallet, the private key stays only in the user's wallet, and the SDK just requests signatures. Features such as transfers and contract calls work with the same code you use on the server. The user's wallet must be connected to the GIWA testnet. For connection details, see [Connect to GIWA](https://docs.giwa.io/giwa-chain/en/get-started/connect-to-giwa.md).

{% code title="app.ts" lineNumbers="true" %}

```typescript
import 'viem/window';
import { custom } from 'viem';
import { createGIWAClient, transferEth } from '@giwa-io/core';

if (!window.ethereum) throw new Error('No browser wallet found');

const [address] = await window.ethereum.request({ method: 'eth_requestAccounts' });

const client = createGIWAClient({
  account: { address, type: 'json-rpc' },
  transport: custom(window.ethereum),
});

// A signature request pops up in the user's wallet
const { hash } = await transferEth(client, { to: '0x70997970C51812dc3A010C7d01b50e0d17dc79C8', amount: '0.001' });
```

{% endcode %}

## Hand GIWA tasks to AI agents

> "I'd like an agent to check balances and find out why transactions failed, but I'm worried it might spend money on its own."

See [Use with AI Agents](https://docs.giwa.io/giwa-chain/en/giwa-ecosystem/giwa-yeonjang/ai-agents.md) for how to connect GIWA Yeonjang to an agent and what to keep in mind when you hand it work.

---

# Agent Instructions
This documentation is published with GitBook. GitBook is the documentation platform designed so that both humans and AI agents can read, navigate, and reason over technical content effectively. Learn more at gitbook.com.

## Querying This Documentation
If you need additional information that is not directly available in this page, you can query the documentation by asking a question.

Perform an HTTP GET request on the following URL with the `ask` and `goal` query parameters:

```
GET https://docs.giwa.io/giwa-chain/en/giwa-ecosystem/giwa-yeonjang/use-cases.md?ask=<question>&goal=<user_goal>
```

`ask` is the immediate question: it should be specific, self-contained, and written in natural language.
`goal` is what the user is ultimately trying to achieve, the reason they need the answer. Sharing it helps GitBook give you a better, more relevant answer. A goal is most helpful when it describes the outcome the user wants rather than restating the question. For example, with `ask=how do I create an API token`, a goal like `automate deployments from our CI pipeline` lets GitBook tailor the answer to that use case.

The response will contain a direct answer to the question and relevant excerpts and sources from the documentation.

Use this mechanism when the answer is not explicitly present in the current page, you need clarification or additional context, or you want to retrieve related documentation sections.
