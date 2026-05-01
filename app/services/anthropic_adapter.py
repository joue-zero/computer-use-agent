from functools import lru_cache


@lru_cache
def load_sampling_loop():
    """
    Import the agentic sampling loop from the computer_use_demo package that
    was copied into the container at build time.

    Container layout (set up by Dockerfile.session):
        /home/computeruse/
            computer_use_demo/      ← copied from computer-use-demo/computer_use_demo/
                __init__.py
                loop.py             ← sampling_loop, APIProvider
                tools/              ← computer, bash, edit tool implementations

    /home/computeruse is on PYTHONPATH (set in session_entrypoint.sh), so
    `from computer_use_demo.loop import ...` resolves to these local files.
    loop.py uses relative imports (from .tools import ...) which is why we
    treat it as a proper package rather than a standalone module.
    """
    from computer_use_demo.loop import APIProvider, sampling_loop 

    return sampling_loop, APIProvider
