import sys
from functools import lru_cache


@lru_cache
def load_sampling_loop():
    """
    Import the Anthropic computer-use sampling loop.

    The session container is built FROM the Anthropic quickstart base image,
    which installs `computer_use_demo` via `pip install -e .` from
    /home/computeruse. Try a direct import first; if that fails, add the
    known source directory as a fallback so the editable install is found.
    """
    try:
        from computer_use_demo.loop import APIProvider, sampling_loop  # noqa: PLC0415

        return sampling_loop, APIProvider
    except ModuleNotFoundError:
        pass

    # Fallback: editable-install .pth may not be on sys.path in all environments.
    quickstart_home = "/home/computeruse"
    if quickstart_home not in sys.path:
        sys.path.insert(0, quickstart_home)

    from computer_use_demo.loop import APIProvider, sampling_loop  # noqa: PLC0415

    return sampling_loop, APIProvider
