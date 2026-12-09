> For the complete documentation index, see [llms.txt](https://docs.giwa.io/llms.txt). Markdown versions of documentation pages are available by appending `.md` to page URLs; this page is available as [Markdown](https://docs.giwa.io/giwa-chain/en/tools/oracles.md). Agents can also search and read this documentation through its [MCP server](https://docs.giwa.io/~gitbook/mcp).

# Oracles

Check out the oracle options available on GIWA.

## What is an Oracle?

A blockchain oracle is a system that allows **on-chain smart contracts to access data from the external world**.

Since blockchains operate in a closed environment, they cannot directly retrieve off-chain information such as prices, weather data, exchange rates, or API responses. Therefore, for a smart contract to execute based on real-world information, **it needs an oracle to deliver that data**.

In other words, an oracle serves as a *data bridge* that connects **on-chain and off-chain information**.

***

## Oracle Services Available on GIWA Sepolia

{% hint style="warning" %}
The information below is based on content provided by each service operator or sourced from third-party materials. It has been prepared using information we deemed reliable at the time of writing, but may contain inaccuracies or differ from the latest details. For more accurate and up-to-date information, please refer to the official website of each service provider.
{% endhint %}

### RedStone Oracles

[RedStone](https://redstone.finance/) is a modular blockchain oracle protecting billions of dollars of value onchain, specializing in yield-bearing assets for DeFi.

Trusted by both major institutional players and blue chip DeFi protocols such as Spark, Pendle, Morpho, Ethena, Compound, Euler and more. RedStone is also the official oracle provider for Securitize, providing price feeds for assets such as BlackRock BUIDL, VanEck VBILL or Apollo ACRED.

RedStone provides both the Push and Pull models on GIWA, delivering reliable and accurate data feeds.

#### Push Model

The Push model is widely adopted in blue-chip protocols such as Aave, Compound, Morpho.

RedStone provides an end to end Push model solution with no need to run any additional infrastructure - the price feeds are constantly updated in the price feed smart contract and can be queried directly onchain.

The integration process is straightforward which makes the Push model the best choice for most use cases. More information on how to start using it can be found in[ this guide](https://docs.redstone.finance/docs/stage1-market-data/price-feeds/push-model/).

For a list of supported assets on GIWA Sepolia as well as the price feed smart contract addresses, visit[ RedStone WebApp](https://app.redstone.finance/push-feeds?networks=91342).

Using RedStone is free of charge for GIWA builders. If you would like to request more assets, please contact RedStone on the designated channel[ on Discord](https://discord.gg/redstonedefi).

#### Pull Model

Pull oracle model offers a wide choice of assets with low latency of updates.

In the Pull model, the user delivers a data feed onchain together with its transaction.

GIWA builders can use 300+ feeds supported by the robust RedStone Pull model, including such assets as a wide array of RWAs, USDC, USDT, USDe and much more.

To integrate the Pull model, follow[ these steps](https://docs.redstone.finance/docs/stage1-market-data/price-feeds/pull-model/) and visit[ RedStone WebApp](https://app.redstone.finance/pull-feeds) for the full list of supported feeds.

---

# Agent Instructions
This documentation is published with GitBook. GitBook is the documentation platform designed so that both humans and AI agents can read, navigate, and reason over technical content effectively. Learn more at gitbook.com.

## Querying This Documentation
If you need additional information that is not directly available in this page, you can query the documentation by asking a question.

Perform an HTTP GET request on the following URL with the `ask` and `goal` query parameters:

```
GET https://docs.giwa.io/giwa-chain/en/tools/oracles.md?ask=<question>&goal=<user_goal>
```

`ask` is the immediate question: it should be specific, self-contained, and written in natural language.
`goal` is what the user is ultimately trying to achieve, the reason they need the answer. Sharing it helps GitBook give you a better, more relevant answer. A goal is most helpful when it describes the outcome the user wants rather than restating the question. For example, with `ask=how do I create an API token`, a goal like `automate deployments from our CI pipeline` lets GitBook tailor the answer to that use case.

The response will contain a direct answer to the question and relevant excerpts and sources from the documentation.

Use this mechanism when the answer is not explicitly present in the current page, you need clarification or additional context, or you want to retrieve related documentation sections.
