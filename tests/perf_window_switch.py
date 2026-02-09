import sys

sys.path.append("..")
sys.modules["keyszer.xorg"] = __import__('lib.xorg_mock',
    None, None, ["get_active_window_wm_class"])

import time

from evdev import InputEvent
from evdev.ecodes import EV_KEY, EV_REL
import lib.xorg_mock as xorg_mock

from xwaykeyz import transform
from xwaykeyz.config_api import *
from xwaykeyz.models.action import Action
from xwaykeyz.models.key import Key

from xwaykeyz.output import setup_uinput
from xwaykeyz.transform import boot_config, on_event, reset_transform
from xwaykeyz.lib.key_context import KeyContext

CONFIG_HEADER = b"""
import re
#from keyszer.config_api import *
"""

def set_window(name):
    """Set window using the mock."""
    xorg_mock.set_window(name)

# Instrumentation: Track cache hits and misses
_cache_hits = 0
_cache_misses = 0

# Patch KeyContext to use mock window data directly
_original_key_context_init = KeyContext.__init__

def _mock_key_context_init(self, device, window_context):
    self._X_ctx = None
    self._device = device
    self._win_ctx_provider = None  # Don't use the provider in tests

@property
def _mock_wm_class(self):
    # Use the mock's get_xorg_context to get the window
    ctx = xorg_mock.get_xorg_context()
    return ctx["wm_class"]

@property
def _mock_wm_name(self):
    # Use the mock's get_xorg_context to get the window
    ctx = xorg_mock.get_xorg_context()
    return ctx["wm_name"]

@property
def _mock_wndw_ctxt_error(self):
    ctx = xorg_mock.get_xorg_context()
    return ctx["wndw_ctxt_error"]

# Apply the patches
KeyContext.__init__ = _mock_key_context_init
KeyContext.wm_class = _mock_wm_class
KeyContext.wm_name = _mock_wm_name
KeyContext.wndw_ctxt_error = _mock_wndw_ctxt_error

# Set up instrumentation for keymap cache (only if it exists)
# DISABLED for performance testing - no instrumentation overhead
_original_get_active_keymaps = None
_instrumentation_enabled = False  # Set to True to enable hit/miss tracking

if _instrumentation_enabled and hasattr(transform, '_get_active_keymaps_with_cache'):
    _original_get_active_keymaps = transform._get_active_keymaps_with_cache

def _instrumented_get_active_keymaps(ctx):
    global _cache_hits, _cache_misses
    cache_key = (ctx.device_name or "", ctx.wm_class or "", ctx.wm_name or "")

    if cache_key in transform._context_keymap_cache:
        _cache_hits += 1
    else:
        _cache_misses += 1

    return _original_get_active_keymaps(ctx)

def reset_instrumentation():
    global _cache_hits, _cache_misses
    _cache_hits = 0
    _cache_misses = 0

def get_instrumentation():
    return {"hits": _cache_hits, "misses": _cache_misses}

class UInputStub:
    def __init__(self):
        self.queue = []
        self.name = "xwaykeyz-uinput-stub"

    def syn(self):
        pass

    def write_event(self, event):
        pass

    def write(self, type, code, value):
        pass

    def keys(self):
        return [(x[2], x[1]) for x in self.queue if x[0] == EV_KEY]

    def close(self):
        pass

class DeviceStub:
    """Stub for InputDevice to use in benchmarks."""
    def __init__(self, name="benchmark-device-stub"):
        self.name = name

    def leds(self):
        return []

def eval_config(path):
    with open(path, "rb") as file:
        config_code = CONFIG_HEADER + file.read()
        exec(compile(config_code, path, 'exec'), globals())

def setup():
    global _out
    _out = UInputStub()
    setup_uinput(_out)
    reset_configuration()

def reset_transform_with_cache_clear():
    """Reset transform and clear the keymap cache."""
    reset_transform()
    if hasattr(transform, '_context_keymap_cache'):
        transform._context_keymap_cache.clear()
    reset_instrumentation()

# Patch the cache function with instrumentation (only if it exists)
if hasattr(transform, '_get_active_keymaps_with_cache'):
    if _instrumentation_enabled:
        transform._get_active_keymaps_with_cache = _instrumented_get_active_keymaps
    _has_keymap_cache = True
else:
    # No keymap cache in this version - always "miss"
    _has_keymap_cache = False

def get_cache_stats():
    """Return cache size and stats."""
    if hasattr(transform, '_context_keymap_cache'):
        return {
            "size": len(transform._context_keymap_cache),
            "entries": list(transform._context_keymap_cache.keys())
        }
    return {"size": 0, "entries": []}

def test_window_switching_single_device(
    windows,
    keys_per_window=10,
    cycles=100,
    device_name="benchmark-device"
):
    """
    Test cache behavior with window switching.

    Pattern: For each window, press N keys, then switch to next window.
    This creates alternating cache hits and misses.

    With multi-entry cache: hits when returning to previously visited windows
    With single-entry cache: misses on every window switch
    """
    device = DeviceStub(device_name)
    keys = "QWERTYUIOPASDFGHJKLZXCVBNM"
    keys = [getattr(Key, key) for key in keys]

    press = InputEvent(0, 0, EV_KEY, 0, Action.PRESS)
    release = InputEvent(0, 0, EV_KEY, 0, Action.RELEASE)

    reset_transform_with_cache_clear()
    cache_before = get_cache_stats()

    start = time.time()
    total_keypresses = 0

    for cycle in range(cycles):
        for window in windows:
            set_window(window)
            # Press N keys in this window context
            for i in range(keys_per_window):
                key = keys[i % len(keys)]
                press.code = key
                on_event(press, device)
                release.code = key
                on_event(release, device)
                total_keypresses += 1

    finish = time.time()
    diff = finish - start

    cache_after = get_cache_stats()

    if _instrumentation_enabled:
        inst = get_instrumentation()
        cache_hits = inst["hits"]
        cache_misses = inst["misses"]
        hit_rate = inst["hits"] / (inst["hits"] + inst["misses"]) if (inst["hits"] + inst["misses"]) > 0 else 0
    else:
        cache_hits = "N/A"
        cache_misses = "N/A"
        hit_rate = None

    return {
        "time": diff,
        "total_keypresses": total_keypresses,
        "keys_per_second": total_keypresses / diff,
        "microseconds_per_key": diff / total_keypresses * 1000 * 1000,
        "cache_size_before": cache_before["size"],
        "cache_size_after": cache_after["size"],
        "cache_hits": cache_hits,
        "cache_misses": cache_misses,
        "hit_rate": hit_rate,
    }

def test_multi_device_window_switching(
    devices,
    windows,
    keys_per_context=5,
    cycles=50
):
    """
    Test cache behavior with multiple devices AND window switching.

    This creates (device, window) combinations that should each
    get their own cache entry.
    """
    keys = "QWERTYUIOPASDFGHJKLZXCVBNM"
    keys = [getattr(Key, key) for key in keys]

    press = InputEvent(0, 0, EV_KEY, 0, Action.PRESS)
    release = InputEvent(0, 0, EV_KEY, 0, Action.RELEASE)

    reset_transform_with_cache_clear()

    start = time.time()
    total_keypresses = 0

    for cycle in range(cycles):
        for device_name in devices:
            device = DeviceStub(device_name)
            for window in windows:
                set_window(window)
                for i in range(keys_per_context):
                    key = keys[i % len(keys)]
                    press.code = key
                    on_event(press, device)
                    release.code = key
                    on_event(release, device)
                    total_keypresses += 1

    finish = time.time()
    diff = finish - start
    cache_after = get_cache_stats()

    if _instrumentation_enabled:
        inst = get_instrumentation()
        cache_hits = inst["hits"]
        cache_misses = inst["misses"]
        hit_rate = inst["hits"] / (inst["hits"] + inst["misses"]) if (inst["hits"] + inst["misses"]) > 0 else 0
    else:
        cache_hits = "N/A"
        cache_misses = "N/A"
        hit_rate = None

    return {
        "time": diff,
        "total_keypresses": total_keypresses,
        "keys_per_second": total_keypresses / diff,
        "microseconds_per_key": diff / total_keypresses * 1000 * 1000,
        "cache_size_after": cache_after["size"],
        "unique_contexts": len(devices) * len(windows),
        "cache_hits": cache_hits,
        "cache_misses": cache_misses,
        "hit_rate": hit_rate,
    }

def test_cache_pressure(
    num_contexts=150,  # More than MAX_CACHE_SIZE (100)
    keys_per_context=5
):
    """
    Test cache eviction behavior under pressure.

    Creates more unique (device, window) combinations than MAX_CACHE_SIZE
    to test eviction behavior.
    """
    keys = "QWERTYUIOP"

    press = InputEvent(0, 0, EV_KEY, 0, Action.PRESS)
    release = InputEvent(0, 0, EV_KEY, 0, Action.RELEASE)

    reset_transform_with_cache_clear()

    start = time.time()
    total_keypresses = 0

    # Create unique contexts beyond cache size
    for i in range(num_contexts):
        device = DeviceStub(f"device-{i % 10}")  # 10 different devices
        window = f"Window_{i}"  # 150 different windows
        set_window(window)

        for key_char in keys:
            key = getattr(Key, key_char)
            press.code = key
            on_event(press, device)
            release.code = key
            on_event(release, device)
            total_keypresses += 1

    finish = time.time()
    diff = finish - start
    cache_after = get_cache_stats()

    if _instrumentation_enabled:
        inst = get_instrumentation()
        cache_hits = inst["hits"]
        cache_misses = inst["misses"]
        hit_rate = inst["hits"] / (inst["hits"] + inst["misses"]) if (inst["hits"] + inst["misses"]) > 0 else 0
    else:
        cache_hits = "N/A"
        cache_misses = "N/A"
        hit_rate = None

    return {
        "time": diff,
        "total_keypresses": total_keypresses,
        "keys_per_second": total_keypresses / diff,
        "microseconds_per_key": diff / total_keypresses * 1000 * 1000,
        "contexts_created": num_contexts,
        "cache_size_after": cache_after["size"],
        "max_cache_size": getattr(transform, 'MAX_CACHE_SIZE', None),
        "cache_hits": cache_hits,
        "cache_misses": cache_misses,
        "hit_rate": hit_rate,
    }

def main():
    setup()
    reset_transform_with_cache_clear()

    eval_config("fixtures/kinto.cfg")
    boot_config()
    print(f"Loaded {len(transform._KEYMAPS)} keymaps")
    if hasattr(transform, 'MAX_CACHE_SIZE'):
        print(f"Max cache size: {transform.MAX_CACHE_SIZE}")
    else:
        print("Keymap cache: NOT IMPLEMENTED (baseline)")
    print()

    # Test 1: Window Switching with Single Device
    # Use windows that match patterns in kinto.cfg for different keymaps
    print("=" * 60)
    print("TEST 1: Window Switching (Single Device)")
    print("=" * 60)
    # These window names match patterns in kinto.cfg to trigger different keymaps:
    # - "gnome-terminal" matches terminals list → gets terminal-specific keymaps
    # - "Firefox" matches browsers list → gets browser-specific keymaps
    # - "code" matches mscodes list → gets VS Code-specific keymaps
    # - "Sublime_text" matches sublimes list → gets Sublime-specific keymaps
    # - "GenericApp" doesn't match any pattern → gets default keymaps
    windows_keymap_types = [
        ("gnome-terminal", "terminal"),
        ("Firefox", "browser"),
        ("code", "editor"),
        ("Sublime_text", "editor-alt"),
        ("GenericApp", "default"),
    ]

    result = test_window_switching_single_device(
        windows=[w for w, _ in windows_keymap_types],
        keys_per_window=5,
        cycles=20
    )

    print(f"Windows: {len(windows_keymap_types)} (cycling)")
    for w, t in windows_keymap_types:
        print(f"  - {w}: {t}")
    print(f"Keys per window: 5")
    print(f"Cycles: 20")
    print(f"Total keypresses: {result['total_keypresses']:,}")
    print(f"Time: {result['time']:.3f}s")
    print(f"Throughput: {result['keys_per_second']:,.0f} keys/s")
    print(f"Avg latency: {result['microseconds_per_key']:.2f} µs/key")
    print(f"Cache entries: {result['cache_size_before']} → {result['cache_size_after']}")
    if result['hit_rate'] is not None:
        print(f"Cache hits: {result['cache_hits']:,} | misses: {result['cache_misses']:,}")
        print(f"Hit rate: {result['hit_rate']:.1%}")
    else:
        print(f"Cache stats: instrumentation disabled")
    print()

    # Test 2: Multiple Devices with Window Switching
    print("=" * 60)
    print("TEST 2: Multiple Devices + Window Switching")
    print("=" * 60)

    devices = ["keyboard-main", "keyboard-gaming", "mouse-buttons"]
    windows_5 = ["Firefox", "code", "gnome-terminal", "Sublime_text", "GenericApp"]

    result2 = test_multi_device_window_switching(
        devices=devices,
        windows=windows_5,
        keys_per_context=3,
        cycles=10
    )

    print(f"Devices: {len(devices)} ({', '.join(devices)})")
    print(f"Windows: {len(windows_5)} ({', '.join(windows_5)})")
    print(f"Unique contexts: {result2['unique_contexts']}")
    print(f"Total keypresses: {result2['total_keypresses']:,}")
    print(f"Time: {result2['time']:.3f}s")
    print(f"Throughput: {result2['keys_per_second']:,.0f} keys/s")
    print(f"Avg latency: {result2['microseconds_per_key']:.2f} µs/key")
    print(f"Cache entries after: {result2['cache_size_after']}")
    if result2['hit_rate'] is not None:
        print(f"Cache hits: {result2['cache_hits']:,} | misses: {result2['cache_misses']:,}")
        print(f"Hit rate: {result2['hit_rate']:.1%}")
    else:
        print(f"Cache stats: instrumentation disabled")
    print()

    # Test 3: Cache Pressure (Eviction Test)
    print("=" * 60)
    print("TEST 3: Cache Pressure (> MAX_CACHE_SIZE contexts)")
    print("=" * 60)

    result3 = test_cache_pressure(
        num_contexts=120,
        keys_per_context=2
    )

    print(f"Contexts created: {result3['contexts_created']}")
    if result3['max_cache_size']:
        print(f"Max cache size: {result3['max_cache_size']}")
    else:
        print(f"Max cache size: N/A (no cache)")
    print(f"Cache entries after: {result3['cache_size_after']}")
    print(f"Total keypresses: {result3['total_keypresses']:,}")
    print(f"Time: {result3['time']:.3f}s")
    print(f"Throughput: {result3['keys_per_second']:,.0f} keys/s")
    print(f"Avg latency: {result3['microseconds_per_key']:.2f} µs/key")
    if result3['hit_rate'] is not None:
        print(f"Cache hits: {result3['cache_hits']:,} | misses: {result3['cache_misses']:,}")
        print(f"Hit rate: {result3['hit_rate']:.1%}")
    else:
        print(f"Cache stats: instrumentation disabled")
    print()

    print("=" * 60)
    print("INTERPRETATION")
    print("=" * 60)
    if _has_keymap_cache:
        print(f"- Test 1: {result['cache_size_after']} cached window contexts")
        if result['hit_rate'] is not None:
            print(f"         Hit rate: {result['hit_rate']:.1%} (higher = better)")
        print(f"- Test 2: {result2['unique_contexts']} unique (device, window) combos")
        if result2['hit_rate'] is not None:
            print(f"         Hit rate: {result2['hit_rate']:.1%}")
        if result3['max_cache_size']:
            print(f"- Test 3: Created {result3['contexts_created']} contexts (> MAX_CACHE_SIZE)")
            if result3['hit_rate'] is not None:
                print(f"         Cache eviction occurred, hit rate: {result3['hit_rate']:.1%}")
    else:
        print("- Keymap cache NOT implemented - this is the baseline")
        print("- All window contexts cause full keymap matching")
        print("- Compare with cached versions to see improvement")
    print()
    if _has_keymap_cache:
        print("The multi-entry cache shows its benefit when:")
        print("  1. Switching between windows repeatedly (Test 1)")
        print("  2. Using multiple devices with different windows (Test 2)")
        print()
    print("To compare implementations:")
    print("  1. This version: keymap cache " + ("ENABLED" if _has_keymap_cache else "DISABLED"))
    print("  2. Instrumentation: " + ("ENABLED" if _instrumentation_enabled else "DISABLED (faster)"))
    print("  3. Run on other branches to compare")


if __name__ == "__main__":
    main()
