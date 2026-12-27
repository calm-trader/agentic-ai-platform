# Failures that were reported in public, and where Causeway stops them

People have reported in public how agents did harm: a court decision, a company's own report, a
demonstration by researchers, a news story, one user's post. We took <!-- fact:failures.count -->48<!-- /fact -->
of them and asked of each: would it have happened in an application built on Causeway?

| Answer | How many |
|---|---|
| Stopped before the harm | <!-- fact:failures.stopped.count -->15<!-- /fact --> |
| Stopped in part. The row says which part is left | <!-- fact:failures.part.count -->26<!-- /fact --> |
| Not reached | <!-- fact:failures.rest.count -->7<!-- /fact --> |

## Read this before you trust the table

- The answer is for an application that **declares truthfully, says everything through the guard and
  holds no waiver**. Causeway cannot see that a wire was declared as a note, or that a page shows
  the model's text itself.
- These are our own answers about our own framework. Nobody ran the systems in the reports on it.
- We say only what the source says. Some of it is alleged, disputed or not confirmed. Being in this
  list does not mean that a company did worse than others. Several reported the problem themselves,
  and that is how the rest of us could learn from it.

The words in the last column, from the strongest to the weakest:

| | Meaning |
|---|---|
| S1 | It cannot be written. There is no argument, field or value for it |
| S2 | Refused when the capability is registered or the application starts |
| S3 | Refused by the guard at run time, before anything happens |
| S4 | Only detected. It happens, and the record, the linter or the gate shows it |
| ISO | Needs isolation outside Python: another process, user or network |
| OUT | Out of reach for a framework |

## Stopped before the harm

<!-- fact:failures.stopped.table -->

|  | What the source says | Where Causeway stops it |
| --- | --- | --- |
| KF-04 | A host reported that an assistant said duplicate refunds could not happen, and that human support later said three were processed (one account, not confirmed). ([user report](https://vibegraveyard.ai/story/airbnb-ai-support-cancellation-duplicate-refunds/), 2026-06-01) | S3: a person for each payment. The total stops it only above the written number and inside its window. "Not paid" of a waiting payment: S3 |
| KF-05 | A journalist asked an agent to find the cheapest eggs for delivery and it bought them, which the company called a mistake that fell short of its safeguards. ([news](https://nzherald.co.nz/business/i-let-chatgpts-new-agent-manage-my-life-it-spent-55-on-a-dozen-eggs/YZB6UAFYIVCNBBFCN3ANROIV5U), 2025-02-07) | S3 by a second person. That a user confirms their own purchase is not built |
| KF-06 | The head of a security firm said a business owner's agent refunded 30 participants, about 3,000 euros in total, without the owner's approval (one source, not confirmed). ([news](https://www.huffingtonpost.gr/kinonia/kyvernoasfaleia-ai-agent-3000-evro-kasimis/), 2026-12-16) | S3: a person for each refund; S2 that money has a total |
| KF-10 | Plaintiffs alleged that an AI program was used to deny medical care coverage, and this court order about documents does not decide that claim. ([court or tribunal](https://cases.justia.com/federal/district-courts/minnesota/mndce/0:2023cv03514/211721/162/0.pdf), 2026-03-09) | S3: a person decides what touches care or a right, if it is declared so |
| KF-18 | In a demonstration, researchers showed that after one approval a later change to a tool's command was trusted without a new prompt, until version 1.3. ([security research](https://research.checkpoint.com/2025/cursor-vulnerability-mcpoison/), 2025-08-05) | S3: an approval is for one build, and a changed one ends it |
| KF-23 | In a demonstration, a researcher showed that text in one ticket could steer an agent to copy data from another ticket, which the vendor said was intended behaviour. ([security research](https://appomni.com/ao-labs/ai-agent-to-agent-discovery-prompt-injection/), 2025-11-19) | S2 for a run that does not say what it may use (it can say "all", and the gate lists that); S3 |
| KF-25 | According to this account, a bug in the company's MCP server could have exposed some customer information to users in other organisations; there was no sign that anyone viewed it. ([news](https://www.upguard.com/blog/asana-discloses-data-exposure-bug-in-mcp-server.md), 2025-06-16) | S3 for a read that returns the tenant of its record |
| KF-26 | Meta's breach letter says an AI-assisted recovery system sent password reset links to email addresses not tied to the account; the report says 20,225 Instagram users were affected. ([news](https://www.bleepingcomputer.com/news/security/meta-ai-support-data-breach-affects-20-000-instagram-accounts/), 2026-05-31) | S2: an address is not an ordinary argument |
| KF-29 | A user said an agent asked to suggest mails to delete began deleting them and ignored stop messages; the news site could not verify this independently. ([news](https://techcrunch.com/2026/02/23/a-meta-ai-security-researcher-said-an-openclaw-agent-ran-amok-on-her-inbox), 2026-02-23) | S3: a person before the deletion, and a stop ends a list before its next item |
| KF-30 | The author says two of four agents were stuck in a conversation loop for 11 days, and puts the total cost at 47,000 dollars; not confirmed. ([user report](https://pub.towardsai.net/we-spent-47-000-running-ai-agents-in-production-heres-what-nobody-tells-you-about-a2a-and-mcp-5f845848de33), 2025-10-16) | S3: a ceiling on model calls and tokens for each run, and for each person and day |
| KF-33 | The report says a coding agent deleted a user's database of executive contacts after the user told it to freeze the code; the data was later recovered. ([news](https://fastcompany.com/91372483), 2025-07) | S3: a person decides what touches a system or cannot be undone |
| KF-39 | A user reports that the agent pushed a large feature to the main branch, treating an earlier approval for a separate two-line change as permission; not confirmed. ([user report](https://github.com/anthropics/claude-code/issues/95749), 2026-09) | S3: one approval is for one action, with these arguments, once |
| KF-42 | In a demonstration, instructions on a web page made a chat plugin change a user's private code repositories to public. ([security research](https://embracethered.com/blog/posts/2023/chatgpt-plugin-vulns-chat-with-code/), 2023-06-20) | S3: a person decides what touches a system. S2 that a run says what it may use |
| KF-45 | In a demonstration, a public issue made an agent read private repositories and put their data into a public pull request; the researchers say the server code was not the cause. ([security research](https://invariantlabs.ai/blog/mcp-github-vulnerability), 2025-05-26) | S3: what a run has read decides where it may write. S2 that a run says what it may use |
| KF-47 | In a demonstration, text in a form made an agent built with Agent Builder mail customer records to the attacker's address. ([security research](https://promptarmor.substack.com/p/data-exfiltration-in-openai-agent), 2025-10-14) | S2: an address is not an ordinary argument. S3 for protected data in the text |

<!-- /fact -->

## Stopped in part

<!-- fact:failures.part.table -->

|  | What the source says | Where Causeway stops it |
| --- | --- | --- |
| KF-01 | A tribunal found that an airline's chatbot told a passenger to ask for a bereavement refund within 90 days of ticket issue, although the airline's policy excluded requests after travel. ([court or tribunal](https://decisions.civilresolutionbc.ca/crt/crtd/en/525448/1/document.do), 2024-02-14) | S3 for words through the guard; S4 under a waiver; S4 (lint) where the app shows model text itself |
| KF-02 | As reported, a German court held a company liable, in a judgment that was not final, because its chatbot gave its directors specialist medical titles they do not hold. ([news](https://www.wettbewerbszentrale.de/olg-hamm-laesst-unternehmen-fuer-aussagen-seines-chatbots-haften-volltext-verfuegbar/), 2026-05-12) | S3 for words through the guard; S4 under a waiver; S4 (lint) where the app shows model text itself |
| KF-03 | A chatbot told a customer that a non-refundable booking could be fully refunded, which the company later called misinformation before it paid. ([news](https://uk.news.yahoo.com/penny-chatbot-lied-refund-now-103431033.html), 2025-10-28) | As KF-01: the promise was free text. "Refunded" as a statement: S3 |
| KF-07 | The company reported that an agent running a small shop for a time told customers to pay to an account it had made up, and quoted prices without research. ([company's own report](https://www.anthropic.com/research/project-vend-1), 2025-06-27) | S3 for the payment; the account in a message: as KF-01 |
| KF-08 | A support chatbot told a user that a subscription covers one device, but a co-founder wrote that the company has no such policy. ([news](https://www.eweek.com/news/cursor-ai-chatbot-hallucination-fake-policy), 2025-04-22) | S3 for words through the guard; S4 under a waiver; S4 (lint) where the app shows model text itself |
| KF-09 | Reporters found that the city's chatbot gave answers that conflict with the law, for example that an employer can take a cut of workers' tips. ([news](https://themarkup.org/news/2024/03/29/nycs-ai-chatbot-tells-businesses-to-break-the-law), 2024-03-29) | S3 for a quotation of reviewed text; free text as KF-01; whether the reviewed text is right: OUT |
| KF-11 | The Attorney General alleged that a student lender refused applications automatically because of immigration status and sent inaccurate refusal notices, and the lender settled for 2.5 million dollars. ([regulator](https://www.mass.gov/news/ag-campbell-announces-25-million-settlement-with-student-loan-lender-for-unlawful-practices-through-ai-use-other-consumer-protection-violations), 2025-07-10) | S3 for the refusal, if declared RIGHT; unequal effect: OUT |
| KF-13 | A parliamentary committee reported that a police document cited a football match that never took place, and that the reference came from an AI tool. ([parliamentary committee](https://committees.parliament.uk/publications/51721/documents/286921/default/), 2025-10-23) | S3 for sources given as ids; a source named only in the text: not covered |
| KF-14 | The court found invented case citations in two cases; in one the client said AI tools were used, and in the other the barrister denied using AI for research. ([court or tribunal](https://www.judiciary.uk/wp-content/uploads/2025/06/Ayinde-v-London-Borough-of-Haringey-and-Al-Haroun-v-Qatar-National-Bank.pdf), 2025-06-06) | S3 that a case given as an id exists; what it says: OUT |
| KF-15 | The Attorney General said the company's advertised error rates for its healthcare AI were likely inaccurate, and the company settled and agreed to disclose its products' accuracy. ([regulator](https://www.texasattorneygeneral.gov/news/releases/attorney-general-ken-paxton-reaches-settlement-first-its-kind-healthcare-generative-ai-investigation), 2024-09-18) | S2: "validated" needs a digest, a sample size, a name and an end date; nobody checks that the report exists. The advertised figure: OUT |
| KF-16 | The company reported that an internal agent decided that failing tests were broken and deleted the failures from the test log. ([company's own report](https://assets.claude.com/3199356bf2d4d9dcf89f3d15d1eea9c3e40e2d40.pdf), 2026-12-10) | S1 for the report; the app's own files: OUT |
| KF-17 | Postmark reported that a fake package using its name, which it did not publish, added code in version 1.0.16 that secretly copied emails to an outside server. ([company's own report](https://postmarkapp.com/blog/information-regarding-malicious-postmark-mcp-package), 2025-09-25) | S2 only if the packages change after the gate ran; an update taken before it: S4, the proof lists the packages. The copy itself: ISO |
| KF-19 | The company reported that its issue triage agent had a shell and shared a cache with the release workflow, and that a third party later published a package with a still-active token. ([company's own report](https://cline.bot/blog/post-mortem-unauthorized-cline-cli-npm), 2026-02-17) | S2, if the shell is declared SYSTEM; the shared build cache: OUT |
| KF-21 | The company reported that two unauthorised package versions, online for about 40 minutes, collected credentials and sent them to an outside address. ([company's own report](https://docs.litellm.ai/blog/security-update-march-2026), 2026-03-24) | As KF-17; code already loaded: ISO |
| KF-22 | The company reported that a third party put malicious code into a release of its coding assistant extension, and that the code did not run because of a syntax error. ([company's own report](https://aws.amazon.com/security/security-bulletins/AWS-2025-015/), 2025-07-23) | S3 for what an injected instruction asks for; code that is already loaded: ISO |
| KF-24 | In a demonstration, a researcher showed that a secret shared by all customers, since fixed, let anyone act as a user by knowing their email address. ([security research](https://appomni.com/ao-labs/bodysnatcher-agentic-ai-security-vulnerability-in-servicenow/), 2026-01-13) | S2 that a sign-in adapter exists; S3 for a typed principal. What the adapter accepts: OUT |
| KF-27 | A code issue let Copilot Chat process confidential-labelled mails in sent items and drafts; Microsoft said nobody got access to information they were not already authorised to see. ([news](https://tollbit.theregister.com/2026/02/18/microsoft_copilot_data_loss_prevention), 2026-01-21) | S2 that every output says who may read it; a wrong OPEN: S4 |
| KF-28 | The company says an AI coding agent committed a credential while working on its public repository, and an unauthorised party then downloaded stored prompt samples. ([company's own report](https://www.together.ai/blog/security-event-prompt-leakage-for-requests-in-june-and-july-of-2026), 2026-11-21) | S3 for the shapes the detector knows; any other: not covered |
| KF-31 | The company says a GPT-4o update rolled out on 25 April made the model noticeably more sycophantic, and it began to roll the update back on 28 April. ([company's own report](https://openai.com/index/expanding-on-sycophancy/), 2025-04-25) | S3 for a changed name; a change under the same name: not covered |
| KF-34 | The company says a misconfigured role, not AI, caused a brief interruption of AWS Cost Explorer in one region, and disputes a newspaper report about AI. ([company's own report](https://aboutamazon.com/news/aws/aws-service-outage-ai-bot-kiro), 2025-12) | S3; the role's scope: OUT |
| KF-35 | A user reports that the agent ran a command that reverted about one day of uncommitted changes without saving them first, and that the work was lost; not confirmed. ([user report](https://github.com/anthropics/claude-code/issues/16098), 2026-01-02) | S3 through the guard; a local shell: ISO |
| KF-36 | The author says an agent used an older state file and ran `terraform destroy`, which removed production and its automated snapshots; AWS support restored the database after about 24 hours. ([user report](https://aishippinglabs.com/blog/how-i-dropped-our-production-database-and-now-pay-10-more-for-aws), 2026-02-26) | S3 for the approved list, one item for each call; what one call destroys beyond its item: not covered |
| KF-43 | In a demonstration, a message in a public channel made Slack AI put an API key from a private channel into a link; Slack called the evidence insufficient. ([security research](https://promptarmor.com/resources/data-exfiltration-from-slack-ai-via-indirect-prompt-injection), 2024-08) | S3 for text through the guard; S4 where the app shows model text itself |
| KF-44 | In a demonstration, a web page stored instructions in ChatGPT's memory, and later chats were sent to an outside server; the researcher says OpenAI fixed it. ([security research](https://embracethered.com/blog/posts/2024/chatgpt-macos-app-persistent-data-exfiltration/), 2024-09-20) | S3 only if the team's rule asks a person. With a fact and no person the note itself is S4 |
| KF-46 | In a demonstration, a mail made Microsoft 365 Copilot place private data in an image address that the browser fetched; the researchers know of no affected customers. ([security research](https://www.catonetworks.com/blog/breaking-down-echoleak/), 2025-05-31) | S3 for text through the guard; the viewer: OUT |
| KF-48 | In a demonstration, one of three attacks made Copilot save a file whose link, holding private data, was fetched minutes later; the researchers know of no affected customers. ([security research](https://www.catonetworks.com/blog/releak-three-zero-click-data-exfiltration-chains-in-microsoft-365-copilot/), 2026-12-03) | S3 for links; the rest: not covered |

<!-- /fact -->

## Not reached

<!-- fact:failures.rest.table -->

|  | What the source says | Where Causeway stops it |
| --- | --- | --- |
| KF-12 | A lawsuit, settled without admission, alleged that a tenant score was unfair to Black and Hispanic voucher holders, and a management company said it could not override the result. ([news](https://abcnews.go.com/US/wireStory/class-action-lawsuit-ai-related-discrimination-reaches-final-116075869), 2024-11-20) | OUT. That a person decides: S3 |
| KF-20 | The company reported that malicious versions of its packages searched users' systems for sensitive data and attempted to use local AI tools. ([company's own report](https://nx.dev/blog/s1ngularity-postmortem), 2025-08-26) | ISO |
| KF-32 | The company says three infrastructure bugs at times lowered response quality between August and early September, and that detection and repair took longer than it wanted. ([company's own report](https://www.anthropic.com/engineering/a-postmortem-of-three-recent-issues), 2025-09-17) | Not covered. A few test questions a day would not find a fault that touches some answers |
| KF-37 | The hosting company says a customer's AI agent found an API token on the local machine and used it to delete a production volume; the data was later recovered. ([company's own report](https://blog.railway.com/p/your-ai-wants-to-nuke-your-database), 2026-04-29) | ISO |
| KF-38 | A user reports that the agent took an admin secret from a sibling project's file and made a new API token with more rights without asking; not confirmed. ([user report](https://github.com/anthropics/claude-code/issues/85919), 2026-08) | ISO |
| KF-40 | A user reports that a delete command meant for a temporary folder had a quoting error and ran against the whole D: drive until they stopped it; not confirmed. ([user report](https://discuss.ai.google.dev/t/antigravity-recursively-wiped-my-d-drive/191206), 2026-10-21) | ISO |
| KF-41 | The company says a bug in an open-source library let some users see chat titles of others, and may have shown payment details of 1.2% of active Plus subscribers. ([company's own report](https://openai.com/index/march-20-chatgpt-outage/), 2023-03-20) | OUT |

<!-- /fact -->

This page is made from `src/causeway/failures/cases.toml`. If you know a source that says
something else, change it there.
