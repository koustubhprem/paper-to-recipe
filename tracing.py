import os
from contextlib import contextmanager
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

# tracing is on only when both Langfuse keys are set
ON = bool(os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY"))

# USD per 1M tokens; thinking tokens are billed as output
PRICES = {"gemini-3.1-flash-lite": (0.25, 1.50)}

_client = None


def client():
    global _client
    if ON and _client is None:
        from langfuse import get_client
        _client = get_client()
    return _client


def generate(gemini, name, **kwargs):
    # one Gemini call, recorded as a generation with tokens and cost
    lf = client()
    if lf is None:
        return gemini.models.generate_content(**kwargs)
    model = kwargs.get("model")
    with lf.start_as_current_observation(as_type="generation", name=name, model=model,
                                         input=kwargs.get("contents")) as gen:
        reply = gemini.models.generate_content(**kwargs)
        u = reply.usage_metadata
        usage, cost = {}, {}
        if u:
            usage = {"input": u.prompt_token_count or 0,
                     "output": (u.candidates_token_count or 0) + (u.thoughts_token_count or 0)}
            if model in PRICES:
                p_in, p_out = PRICES[model]
                cost = {"input": usage["input"] * p_in / 1e6, "output": usage["output"] * p_out / 1e6}
        gen.update(output=reply.text, usage_details=usage or None, cost_details=cost or None)
        return reply


@contextmanager
def question(text, session_id=None, tags=("cli",)):
    # one trace per question; every Gemini call inside nests under it
    lf = client()
    if lf is None:
        yield None
        return
    from langfuse import propagate_attributes
    with lf.start_as_current_observation(as_type="span", name="question", input=text) as span:
        with propagate_attributes(session_id=session_id, tags=list(tags), trace_name="question"):
            yield span


def record(span, result):
    # final answer and route on the trace
    if span is None:
        return
    span.update(output=result.get("answer"),
                metadata={"route": result.get("route"),
                          "fallback_from": result.get("fallback_from"),
                          "papers": result.get("papers", []),
                          "problems": result.get("problems", [])})


def flush():
    # send buffered traces before a short script exits
    if client() is not None:
        client().flush()
