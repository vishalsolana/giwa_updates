> For the complete documentation index, see [llms.txt](https://docs.giwa.io/llms.txt). Markdown versions of documentation pages are available by appending `.md` to page URLs; this page is available as [Markdown](https://docs.giwa.io/giwa-chain/en/get-started/smart-contract/develop/foundry.md). Agents can also search and read this documentation through its [MCP server](https://docs.giwa.io/~gitbook/mcp).

# Develop with Foundry

Use Foundry to develop and deploy smart contracts on GIWA.

[Foundry](https://getfoundry.sh/) is a toolkit useful for developing Ethereum applications. It's fast and modular. Once installed, Foundry provides four core developer tools listed below.

* `forge`: Smart contract development, testing, deployment, and verification
* `anvil`: Run a Local Ethereum Node with Network Forking for Development
* `cast`: Contract interaction, sending transactions, and querying chain data
* `chisel`: Solidity REPL for rapid prototyping and debugging

***

## Set up development environment

Install Foundry.

```bash
curl -L https://foundry.paradigm.xyz | bash
foundryup
```

After installing the Foundry toolkit, you can use the `forge` command to create a new Solidity project.

```bash
forge init giwa_project
cd giwa_project
```

The generated `giwa_project` has the following structure.

```
giwa_project/
├── foundry.toml    # a file with project configurations
├── lib             # external libraries used in the project
├── script          # scripts for deployment / simulation
├── src             # project source code directory
└── test            # contract test directory
```

***

## Writing a contract

Let’s start by writing a simple contract.

{% code title="src/Giwa.sol" lineNumbers="true" fullWidth="false" %}

```solidity
// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;

contract Giwa {
    event HelloGiwa();

    function helloGiwa() public {
        emit HelloGiwa();
    }
}

```

{% endcode %}

The code above defines a contract named `Giwa`, which includes a function called `helloGiwa` and an event called `HelloGiwa`.

As [explained earlier](https://docs.giwa.io/giwa-chain/en/get-started/smart-contract/develop.md), high-level Solidity code must be compiled into low-level bytecode before it can run on the EVM. Use the following command to compile the contract:

```
forge build
```

### Writing tests

You can write tests to confirm the contract behaves as intended. With `forge`, you can write tests in Solidity.

{% code title="test/Giwa.t.sol" lineNumbers="true" %}

```solidity
// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;

import {Test} from "forge-std/Test.sol";
import {Giwa} from "../src/Giwa.sol";

contract GiwaTest is Test {
    Giwa public giwa;

    function setUp() public {
        giwa = new Giwa();
    }

    function test_helloGiwa() public {
        vm.expectEmit(true, true, true, true);
        emit Giwa.HelloGiwa();

        giwa.helloGiwa();
    }
}

```

{% endcode %}

To see the results, run the following:

```
forge test
```

If you see the output below, it means the test you wrote has passed successfully.

{% code overflow="wrap" %}

```bash
Ran 1 test for test/Giwa.t.sol:GiwaTest
[PASS] test_helloGiwa() (gas: 10198)
Suite result: ok. 1 passed; 0 failed; 0 skipped; finished in 349.71µs (67.58µs CPU time)

Ran 1 test suite in 118.78ms (349.71µs CPU time): 1 tests passed, 0 failed, 0 skipped (1 total tests)
```

{% endcode %}

***

## Deploying the contract

With `forge`, you can write scripts in Solidity to interact with the chain or deploy contracts.

{% code title="script/Deploy.s.sol" lineNumbers="true" %}

```solidity
// SPDX-License-Identifier: MIT
pragma solidity ^0.8.28;

import {Script} from "forge-std/Script.sol";
import {Giwa} from "../src/Giwa.sol";

contract GiwaScript is Script {
    Giwa public giwa;

    function setUp() public {}

    function run() public {
        vm.startBroadcast();
        giwa = new Giwa();
        vm.stopBroadcast();
    }
}

```

{% endcode %}

{% hint style="info" %}
You can deploy a contract directly with the `forge create` command, without writing a separate deployment script.

However, if you need to deploy multiple contracts at once or manage complex deployment logic, it’s best to create and manage a deployment script as shown above.
{% endhint %}

To deploy the contract on-chain, set environment variables as follows.

{% code title=".env" %}

```
GIWA_SEPOLIA_RPC_URL=https://sepolia-rpc.giwa.io
BLOCKSCOUT_API_URL=https://sepolia-explorer.giwa.io/api
```

{% endcode %}

You can import the wallet to use for deployment `cast` using the following command.

```bash
cast wallet import deployer --interactive
```

Run the script you wrote to perform the deployment. Execute the script like this:

{% hint style="info" %}
Low on gas? [Claim Test ETH](https://docs.giwa.io/giwa-chain/en/get-started/faucets.md) here.
{% endhint %}

```bash
source .env

forge script \
    script/Deploy.s.sol \
    --account deployer \
    --rpc-url $GIWA_SEPOLIA_RPC_URL \
    --broadcast \
    --verify \
    --verifier blockscout \
    --verifier-url $BLOCKSCOUT_API_URL
```

If successful, you should see output like the following.

```
Script ran successfully.

## Setting up 1 EVM.

==========================

Chain 91342

Estimated gas price: 0.000000505 gwei

Estimated total gas used for script: 111632

Estimated amount required: 0.00000000005637416 ETH

==========================

##### 91342
✅  [Success] Hash: <tx-hash>
Contract Address: <your-contract-address>
Block: 19449984
Paid: 0.000000000021725363 ETH (85871 gas * 0.000000253 gwei)

✅ Sequence #1 on 91342 | Total Paid: 0.000000000021725363 ETH (85871 gas * avg 0.000000253 gwei)

==========================

ONCHAIN EXECUTION COMPLETE & SUCCESSFUL.
##
Start verification for (1) contracts
Start verifying contract `<your-contract-address>` deployed on 91342
EVM version: prague
Compiler version: 0.8.28

Submitting verification for [src/Giwa.sol:Giwa] <your-contract-address>.
Submitted contract for verification:
	Response: `OK`
	GUID: ``
	URL: https://sepolia-explorer.giwa.io/address/<your-contract-address>
Contract verification status:
Response: `OK`
Details: `Pass - Verified`
Contract successfully verified
All (1) contracts were verified!
```

From the output above, you can see the contract address and verify on the explorer that the contract was deployed successfully. Once deployed and verified, you can interact with it directly through the explorer UI.

<div data-full-width="false"><figure><img src="https://content.gitbook.com/content/K8rpvQVvw5pWjPgzLUGr/blobs/HFTA5LYY4qd3piyOLcgm/Screenshot%202025-08-26%20at%204.28.04%E2%80%AFPM.png" alt=""><figcaption></figcaption></figure></div>

***

## Learn more

Read more guides in the [Foundry Book](https://getfoundry.sh/).

---

# Agent Instructions
This documentation is published with GitBook. GitBook is the documentation platform designed so that both humans and AI agents can read, navigate, and reason over technical content effectively. Learn more at gitbook.com.

## Querying This Documentation
If you need additional information that is not directly available in this page, you can query the documentation by asking a question.

Perform an HTTP GET request on the following URL with the `ask` and `goal` query parameters:

```
GET https://docs.giwa.io/giwa-chain/en/get-started/smart-contract/develop/foundry.md?ask=<question>&goal=<user_goal>
```

`ask` is the immediate question: it should be specific, self-contained, and written in natural language.
`goal` is what the user is ultimately trying to achieve, the reason they need the answer. Sharing it helps GitBook give you a better, more relevant answer. A goal is most helpful when it describes the outcome the user wants rather than restating the question. For example, with `ask=how do I create an API token`, a goal like `automate deployments from our CI pipeline` lets GitBook tailor the answer to that use case.

The response will contain a direct answer to the question and relevant excerpts and sources from the documentation.

Use this mechanism when the answer is not explicitly present in the current page, you need clarification or additional context, or you want to retrieve related documentation sections.
