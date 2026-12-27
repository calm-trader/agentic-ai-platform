"""Every rule in one table, and the library names the source rules look for.

The library lists are deny lists. A client library that is not listed is not seen,
so a team names its own in ``AppSpec.extra_outbound``.
"""

from __future__ import annotations

from dataclasses import dataclass

from .report import Finding, Severity

E = Severity.ERROR
W = Severity.WARNING


@dataclass(frozen=True, slots=True)
class RuleInfo:
    """What a rule is called, how serious it is, and the usual repair."""

    title: str
    severity: Severity
    fix: str


_MOVE = (
    "Move the call into a capability handler and reach it through guard.submit, "
    "or into a FactProvider if it only reads a fact."
)

RULES: dict[str, RuleInfo] = {
    "CWL001": RuleInfo(
        "source that could not be checked", E, "Fix the path or the syntax. Unread is unsafe."
    ),
    "CWL002": RuleInfo(
        "waiver without a reason", E, "Write `# causeway: allow CWL101 -- why this is safe`."
    ),
    "CWL003": RuleInfo("waiver that does nothing", W, "Remove it, or correct the rule id."),
    "CWL004": RuleInfo(
        "code this checker cannot read", W, "Review it by hand, or move the code to a .py file."
    ),
    "CWL005": RuleInfo(
        "app code that was not read",
        E,
        "Read that folder too: a PATH for `causeway lint`, --source for `causeway gate`.",
    ),
    "CWL101": RuleInfo("network use outside a handler", E, _MOVE),
    "CWL102": RuleInfo("subprocess use outside a handler", E, _MOVE),
    "CWL103": RuleInfo("raw socket use outside a handler", E, _MOVE),
    "CWL104": RuleInfo("database use outside a handler", E, _MOVE),
    "CWL105": RuleInfo("cloud or service SDK use outside a handler", E, _MOVE),
    "CWL106": RuleInfo("mail or messaging use outside a handler", E, _MOVE),
    "CWL107": RuleInfo(
        "model vendor SDK use outside a handler",
        E,
        "Call the model through ModelGateway, which checks the data labels first.",
    ),
    "CWL108": RuleInfo(
        "credential read from the environment",
        E,
        "Use the CredentialGrant the handler receives. It is scoped and short-lived.",
    ),
    "CWL109": RuleInfo("dynamic import", E, "Import the module by name at the top of the file."),
    "CWL110": RuleInfo("code built at run time", E, "Write the code out, or use a dispatch table."),
    "CWL111": RuleInfo("unsafe deserialisation", E, "Use JSON. Loading a pickle can run code."),
    "CWL112": RuleInfo(
        "handler called directly", E, "Call guard.submit. A direct call skips every check."
    ),
    "CWL113": RuleInfo(
        "authority object built by hand",
        E,
        "Let the platform issue it. Your code may read these objects, never make one.",
    ),
    "CWL114": RuleInfo(
        "reaching into the guard or store",
        E,
        "Use the public guard methods. Ask for a missing one.",
    ),
    "CWL115": RuleInfo(
        "store database opened directly", E, "Read it through the Store or the evidence export."
    ),
    "CWL116": RuleInfo(
        "platform refusal swallowed",
        E,
        "Catch the exact exception, keep its action_id, and re-raise everything else.",
    ),
    "CWL117": RuleInfo(
        "retry after an unknown outcome",
        E,
        "The effect may have landed. Call guard.reconcile(action_id) instead.",
    ),
    "CWL118": RuleInfo(
        "error turned into success",
        E,
        "Let the exception leave the callback, so the guard records the outcome as unknown.",
    ),
    "CWL119": RuleInfo(
        "NotExecuted without proof",
        E,
        "Raise it only before the call, or when the other system said it did nothing.",
    ),
    "CWL120": RuleInfo(
        "protected arguments written to a log",
        E,
        "Log intent.action_id. The evidence store already holds the arguments, protected.",
    ),
    "CWL121": RuleInfo(
        "callback that always gives the same answer",
        E,
        "Ask the other system. A reconciler that cannot ask returns None, never False.",
    ),
    "CWL122": RuleInfo(
        "model text sent to a person", E, "Use run.say with a reviewed statement."
    ),
    "CWL123": RuleInfo(
        "prose used as code", E, "Use a fixed command or SQL statement with bound parameters."
    ),
    "CWL201": RuleInfo(
        "generic capability", E, "Name one business action, with typed arguments for it alone."
    ),
    "CWL202": RuleInfo(
        "protected text in an approval",
        W,
        "Mask this text on the review screen for anyone without clearance. "
        "If it matters to the decision, ask a cleared approver. "
        "If it names a payee, give it a pattern.",
    ),
    "CWL204": RuleInfo("protected output with no label", E, "Set OutputSpec.label."),
    "CWL205": RuleInfo(
        "handler returns an undeclared field", W, "Declare an OutputSpec, or stop returning it."
    ),
    "CWL206": RuleInfo(
        "capability may write a fact it does not declare", W,
        "Check the handler. If it changes the fact, name it in writes_facts."
    ),
    "CWL207": RuleInfo(
        "no reconciler at R3 or above", E, "Add one, or an unknown outcome can never be settled."
    ),
    "CWL210": RuleInfo(
        "use case owner is not a person's role", E, "Name a role, such as Director of Claims."
    ),
    "CWL211": RuleInfo("use case review is overdue", E, "Hold the review, then set a new date."),
    "CWL212": RuleInfo(
        "requester role can also approve", W, "Give approval to a role that cannot request."
    ),
    "CWL213": RuleInfo(
        "capability no rule allows", W, "Add an ALLOW rule in the owning pack, or remove it."
    ),
    "CWL214": RuleInfo(
        "read that must have an idempotency key",
        E,
        "Ask only writes for a key. A read never has one, so it would always be refused.",
    ),
    "CWL215": RuleInfo(
        "read that can change something",
        E,
        "Declare what it does: R2 or higher, with a verifier. If it only looks something up, "
        "say so in a waiver.",
    ),
    "CWL216": RuleInfo(
        "rule for a role nobody has", E, "Correct the role, or add it to AppSpec.roles."
    ),
    "CWL217": RuleInfo(
        "threshold that changes nothing",
        W,
        "Remove amount_over from the rule, or make the action one that can run without a person.",
    ),
    "CWL219": RuleInfo(
        "limit that starts again too soon",
        E,
        "Give one limit a window of an hour or more. A shorter one can stand beside it.",
    ),
    "CWL220": RuleInfo(
        "takes something away with no notice asked for",
        W,
        "If it takes a benefit away, make it R3 and allow it only for a purpose for which the "
        "profile asks for a notice. If it does not, give it a name that says what it does.",
    ),
    "CWL221": RuleInfo(
        "payment destination or lookup excluded from party checks",
        W,
        "Set names_party=True for a payee. For a channel or branch, write "
        "`# causeway: allow CWL221 -- reason` above the capability and explain why.",
    ),
}


def finding(
    rule: str, path: str, line: int, message: str, *, severity: Severity | None = None
) -> Finding:
    """Build a finding with the rule's usual severity and fix."""
    info = RULES[rule]
    return Finding(rule, severity or info.severity, path, line, message, info.fix)


def _table(rule: str, names: str) -> dict[str, str]:
    return dict.fromkeys(names.split(), rule)


OUTBOUND: dict[str, str] = {
    **_table(
        "CWL101",
        "requests requests_toolbelt httpx aiohttp urllib.request urllib3 http.client httplib2 "
        "pycurl treq websockets websocket ftplib telnetlib telnetlib3 xmlrpc.client grpc paramiko "
        "fabric asyncssh tornado.httpclient tornado.websocket gql zeep suds kafka aiokafka "
        "confluent_kafka pika aio_pika nats paho webbrowser curl_cffi niquests pysftp "
        "playwright selenium mechanize celery",
    ),
    **_table(
        "CWL102",
        "subprocess os.system os.popen os.execl os.execle os.execlp os.execlpe os.execv os.execve "
        "os.execvp os.execvpe os.spawnl os.spawnle os.spawnlp os.spawnlpe os.spawnv os.spawnve "
        "os.spawnvp os.spawnvpe os.posix_spawn os.posix_spawnp os.startfile pty.spawn pexpect sh "
        "plumbum invoke asyncio.create_subprocess_exec asyncio.create_subprocess_shell",
    ),
    **_table(
        "CWL103",
        "socket _socket asyncio.open_connection asyncio.open_unix_connection ssl.wrap_socket "
        "trio.open_tcp_stream anyio.connect_tcp zmq",
    ),
    **_table(
        "CWL104",
        "sqlite3 aiosqlite psycopg psycopg2 psycopg_pool asyncpg pg8000 pymysql aiomysql MySQLdb "
        "mysql.connector mariadb pymongo motor redis aioredis pyodbc aioodbc pymssql cx_Oracle "
        "oracledb snowflake cassandra elasticsearch opensearchpy neo4j duckdb clickhouse_driver "
        "clickhouse_connect teradatasql databricks trino prestodb ibm_db happybase pinecone "
        "qdrant_client weaviate chromadb django.db sqlalchemy.create_engine "
        "sqlalchemy.engine_from_config sqlalchemy.ext.asyncio.create_async_engine "
        "sqlalchemy.ext.asyncio.AsyncSession sqlalchemy.ext.asyncio.async_sessionmaker "
        "sqlalchemy.orm.Session sqlalchemy.orm.sessionmaker sqlalchemy.orm.scoped_session "
        "sqlmodel.Session sqlmodel.create_engine pandas.read_sql pandas.read_sql_query ldap ldap3",
    ),
    **_table(
        "CWL105",
        "boto3 botocore aioboto3 aiobotocore google.cloud googleapiclient azure msal kubernetes "
        "docker oci hvac simple_salesforce stripe plaid braintree github gitlab jira",
    ),
    **_table(
        "CWL106",
        "smtplib imaplib poplib nntplib aiosmtplib sendgrid mailjet_rest postmarker yagmail "
        "exchangelib twilio slack_sdk slack telegram discord redmail",
    ),
    **_table(
        "CWL107",
        "openai anthropic google.generativeai google.genai vertexai cohere mistralai groq ollama "
        "litellm langchain langchain_openai langchain_anthropic langchain_community "
        "langchain_google_genai langchain_google_vertexai langchain_aws langgraph llama_index "
        "transformers huggingface_hub together replicate fireworks ai21 vllm instructor dspy "
        "pydantic_ai openai_agents agents typesafe typesafe_sdk",
    ),
}
"""Library prefix to rule. The longest matching prefix wins."""

OUTBOUND_RULES = tuple(sorted(set(OUTBOUND.values())))
"""What ``extra_outbound`` may map a name to. All of them fail the build."""

DYNAMIC: dict[str, str] = {
    **_table(
        "CWL109",
        "importlib.import_module importlib.reload importlib.util.spec_from_file_location "
        "importlib.util.module_from_spec importlib.machinery runpy pkgutil.resolve_name imp "
        "builtins.__import__ importlib.__import__",
    ),
    **_table(
        "CWL110",
        "builtins.eval builtins.exec builtins.compile types.FunctionType types.CodeType code "
        "codeop ctypes cffi",
    ),
    **_table(
        "CWL111",
        "pickle.load pickle.loads pickle.Unpickler _pickle.load _pickle.loads cPickle dill.load "
        "dill.loads cloudpickle.load cloudpickle.loads marshal.load marshal.loads shelve.open "
        "joblib.load jsonpickle.decode yaml.unsafe_load yaml.unsafe_load_all yaml.full_load "
        "torch.load pandas.read_pickle numpy.lib.format.open_memmap",
    ),
}
"""Calls that defeat a static reading. Refused everywhere, handlers included."""

AUTHORITY_TYPES = frozenset(
    {"Delegation", "SignedDelegation", "PolicyDecision", "ActionRecord", "Vote", "ExecutionReceipt"}
)

PLATFORM_NAMES = AUTHORITY_TYPES | {
    *("Capability", "CapabilityResult", "FactProvider", "FactRequest", "Fact", "NotExecuted"),
    *("ApprovalRequired", "PolicyDenied", "OutcomeUnknown", "CausewayError", "SqliteStore"),
    *("TransactionGuard", "ActionIntent", "CredentialGrant"),
}
"""Names taken to be ours after ``from causeway... import *``."""

SHADOWABLE = frozenset(
    {"agents", "code", "github", "gitlab", "invoke", "jira", "replicate", "sh", "slack", "together"}
)
"""Listed libraries with everyday names. A local package of that name wins. For all
others both readings are kept, so a local ``requests.py`` cannot hide the real one."""


def rule_for(name: str, table: dict[str, str]) -> str | None:
    """The rule for a resolved dotted name, by longest listed prefix."""
    parts = name.split("(", 1)[0].split(".")
    for size in range(len(parts), 0, -1):
        rule = table.get(".".join(parts[:size]))
        if rule is not None:
            return rule
    return None
