# ruff: noqa
"""Sound code around ``run.act`` and ``dispatch``. None of it may be reported."""
import tenacity

from causeway.adapters import dispatch, resume
from causeway.errors import ApprovalRequired, CausewayError, OutcomeUnknown, PolicyDenied
from causeway.sdk import AgentRun, Platform


def the_same_key_again(run: AgentRun, arguments, doubts):
    """The guard answers a repeat from the store, so this pays once."""
    for attempt in range(3):
        try:
            return run.act("pay", arguments, key="invoice-7")
        except OutcomeUnknown as doubt:
            doubts.append(doubt.action_id)


@tenacity.retry(stop=tenacity.stop_after_attempt(3))
def decorated(run: AgentRun, arguments, invoice):
    return run.act("pay", arguments, key=f"pay-{invoice}")


def a_work_list(run: AgentRun, invoices, doubts):
    for invoice in invoices:
        try:
            run.act("pay", {"invoice": invoice}, key=f"pay-{invoice}")
        except OutcomeUnknown as doubt:
            doubts.append(doubt.action_id)


def numbered_letters(run: AgentRun, doubts):
    for number in range(3):
        try:
            run.act("letter.send", {"piece": f"p-{number}"}, key=f"letter-{number}")
        except OutcomeUnknown as doubt:
            doubts.append(doubt.action_id)


def says_what_came_back(run: AgentRun, arguments):
    try:
        return run.act("pay", arguments, key="k").external_ref
    except CausewayError as answer:
        return answer


def tells_a_person(run: AgentRun, arguments):
    try:
        return run.act("pay", arguments, key="k")
    except OutcomeUnknown as doubt:
        return run.act("desk.tell", {"about": doubt.action_id}, key=f"tell-{doubt.action_id}")


def asks_and_goes_on(run: AgentRun, arguments, supervisor):
    try:
        run.act("pay", arguments, key="k")
    except ApprovalRequired:
        supervisor.decide()
    return run.act("pay", arguments, key="k")


def must_be_refused(run: AgentRun, arguments):
    try:
        run.act("pay", arguments, key="k")
    except PolicyDenied:
        pass
    else:
        raise AssertionError("this should have been refused")


def an_agent_loop(run: AgentRun, model, messages):
    while True:
        reply = model.create(messages)
        for call in reply.tool_calls:
            messages.append(dispatch(run, call.name, call.arguments, call.id))
        if not reply.tool_calls:
            return messages


def one_call_at_a_time(run: AgentRun, model):
    for _ in range(20):
        call = model.next_call()
        if call is None:
            return
        model.answer(dispatch(run, call.name, call.arguments, call.id))


def busy(run: AgentRun, call, wait):
    for attempt in range(3):
        answer = dispatch(run, call.name, call.arguments, call.id)
        if answer["code"] != "unavailable":
            return answer
        wait(attempt)


def approved(run: AgentRun, action_id):
    return resume(run, action_id)


def another_kind_of_act(robot, stage):
    try:
        robot.act(stage)
    except Exception:
        return None


def script(platform: Platform):
    return platform


RUN = Platform.build(None).begin(
    principal=None, workload=None, purpose="p", subject="C-7", capabilities=frozenset({"pay"})
)
try:
    RUN.act("pay", {}, key="k")
except PolicyDenied as refusal:
    print("no:", refusal)
