"""This file should NOT trigger false positives."""

# Normal usage of words that might look like LLM names
claude_monet = "famous painter"
llama_count = 42
mistral_wind = "strong wind in southern France"
grok_the_concept = True
gemini_zodiac = "May 21 - June 20"
cursor_position = (10, 20)
copilot_seat = "right seat in cockpit"
bolt_size = "M10"
yi_jing = "Book of Changes"
cohere_nt = "making sense together"
codex_alimentarius = "food standards"

# These should NOT match
def deep_seek(data, target):
    """Deep search through nested data."""
    for item in data:
        if item == target:
            return True
    return False

# Normal variable names
command_runner = "execute"
agent_smith = "matrix character"
windsurf_board = "190cm"
