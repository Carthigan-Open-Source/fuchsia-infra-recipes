# Copyright 2026 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from recipe_engine import config_types, recipe_api

from PB.recipe_modules.fuchsia.resultstore.properties import InputProperties

if TYPE_CHECKING:
    from . import DEPS


class ResultStoreApi(recipe_api.RecipeApi):
    """ResultStoreApi contains functions for using the ResultStore service.

    Specifically, this configures and uses tools from the 'rsclient' package.
    """

    m: DEPS

    def __init__(self, props: InputProperties, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        self._resultstore_instance = props.resultstore_instance
        self._cas_instance = props.cas_instance
        self._project_id = props.project_id
        self._results_url = props.results_url

    @contextmanager
    def __call__(
        self, log_dir: config_types.Path, proxy_env: Mapping[str, Any]
    ) -> Iterator[None]:
        """Modifies context environment before executing wrapped steps.

        Args:
          log_dir (Path): root build log dir.
          proxy_env (dict[str,str]): environment dictionary from a
              buildproxywrap instance.
        """
        working_dir = log_dir / "resultstore"
        self.m.file.ensure_directory("rsclient log dir", working_dir)

        with self.m.context(env=self._env(working_dir, proxy_env)):
            try:
                # no steps
                yield  # e.g. back to fint/ninja build
            finally:
                # no steps
                pass

    def _env(
        self, working_dir: config_types.Path, proxy_env: Mapping[str, Any]
    ) -> dict[str, str]:
        # These environment variable influence the operation of the 'rsproxy'
        # tool (from the 'rsclient' package).
        # The RS_* environment variables override the corresponding
        # config flags with the same base name.
        # For security, prevent co-opting endpoints by taking values from
        # the properties controlled in infra configs, rather than source files.

        # The proxy_env comes from buildproxywrap, which plumbs sockets
        # to the sandboxed build environment.
        rs_service = "unix://" + str(
            proxy_env.get("RSCLIENT_resultstore_socket_path", "")
        )
        cas_service = "unix://" + str(proxy_env.get("BAZEL_rbe_socket_path", ""))
        env = {
            "RS_rs_service": rs_service,
            "RS_rs_instance": self._resultstore_instance,
            "RS_cas_service": cas_service,
            "RS_cas_instance": self._cas_instance,
            "RS_project_id": self._project_id,
            "RS_results_url": self._results_url,
            # Set log paths within the task working directory.
            # The eventual consumer of this path needs to ensure
            # that the log dir is unique per invocation.
            "RS_log_dir": f"{working_dir}/rsproxy_logs",
            # Use GCE credentials by default. Infrastructure presents an
            # emulated GCE metadata server in all environments for uniformity.
            "RS_use_application_default_credentials": "false",
            "RS_use_gce_credentials": "true",
            "RS_experimental_credentials_helper": "",  # disable, override cfg
        }
        return env
