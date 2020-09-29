# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from PB.recipe_modules.recipe_engine.led.properties import InputProperties

from RECIPE_MODULES.recipe_engine.led import api

# Pinned version of led.
LED_VERSION = "git_revision:d8b7d81ba05a6575328580f4ae39e361c57e96dc"


class LedApi(api.LedApi):
    """A wrapper around recipe_engine/led module that uses a pinned version of led.

    # TODO(crbug.com/1073058): This entire recipe module is a hack and should be
    # removed when fixed.
    """

    def __init__(self, **kwargs):
        # The $recipe_engine/led property does not get passed through here, so
        # we lose that information when using this wrapper module. Thus, we need
        # to first call __init__ with empty properties to instantiate the module
        # so that we can access the properties in initialize(). Launched led
        # tasks have the $recipe_engine/led property set, so in order to use
        # them with this wrapper module, we need to manually get them from the
        # properties and apply them to the appropriate fields.
        super(LedApi, self).__init__(InputProperties(), **kwargs)

    def initialize(self):
        # Get the $recipe_engine/led input properties and re-perform the
        # initialization steps with them.
        props = InputProperties(
            **self.m.properties.thaw().get("$recipe_engine/led", {})
        )
        self._run_id = props.led_run_id
        if props.HasField("isolated_input"):
            self._isolated_input = props.isolated_input
        else:
            self._isolated_input = None

        if props.HasField("cipd_input"):
            self._cipd_input = props.cipd_input
        else:
            self._cipd_input = None
        super(LedApi, self).initialize()

    def _ensure_led(self):
        """Ensure the pinned version of led.

        Although we'd like to get some signal as to when the latest version
        becomes incompatible with our recipes, led tasks are always run in
        experimental mode, so we cannot use that as a way to test the latest
        version since the recipes.py recipe launches led tasks and we want them
        to continue to use the pinned version of led. Instead, the latest
        version will have to be tested manually by updating the pin.
        """
        if self._led_path:
            return

        ensure_file = self.m.cipd.EnsureFile().add_package(
            "infra/tools/luci/led/${platform}", LED_VERSION
        )
        led_path = self.m.path["cache"].join("led")
        self.m.cipd.ensure(led_path, ensure_file)

        self._led_path = led_path
