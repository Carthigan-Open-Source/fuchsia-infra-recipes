# Copyright 2021 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from enum import Enum
from typing import TYPE_CHECKING, Any

from google.protobuf import json_format

from recipe_engine import config_types, recipe_api

from PB.go.fuchsia.dev.foundry_x.re_client.api.proxy import log as log_pb2
from PB.go.fuchsia.dev.foundry_x.re_client.api.stats import stats as stats_pb2
from PB.recipe_modules.fuchsia.rbe import rbe_metrics
from PB.recipe_modules.fuchsia.rbe.properties import InputProperties

from RECIPE_MODULES.fuchsia.utils import pluralize

if TYPE_CHECKING:
    from . import DEPS

RECLIENT_CXX_WRAPPER = "reclient-cxx-wrapper.sh"

# For builds using the goma input processor, sometimes the deps cache file is
# too big for the default setting.  So just set the max file size permitted to
# be large enough.
_DEPS_CACHE_MAX_MB = "512"


# Helper function to serialize protos to dictionary expected by BQ.
#
# json_format.MessageToDict converts proto maps to dicts, which are
# incompatible with the corresponding BQ schema, so they are manually
# converted to lists.
def record_to_bq_dict(record: log_pb2.LogRecord) -> dict[str, Any]:
    def map_to_list(m: Mapping[str, Any]) -> list[dict[str, Any]]:
        return [{"key": k, "value": v} for k, v in sorted(m.items())]

    def map_to_list_proto_val(m: Mapping[str, Any]) -> list[dict[str, Any]]:
        return [
            {"key": k, "value": json_format.MessageToDict(v)}
            for k, v in sorted(m.items())
        ]

    def rerun_metadata_map_to_list(
        dct: Iterable[dict[str, Any]], metadata: Iterable[Any]
    ) -> None:
        for elm, data in zip(dct, metadata, strict=False):
            elm["output_file_digests"] = map_to_list(data.output_file_digests)
            elm["output_directory_digests"] = map_to_list(data.output_directory_digests)
            elm["event_times"] = map_to_list(data.event_times)

    record_dict = json_format.MessageToDict(record, preserving_proto_field_name=True)

    record_dict["command"]["platform"] = map_to_list(record.command.platform)
    if "input" in record_dict["command"]:
        record_dict["command"]["input"]["environment_variables"] = map_to_list(
            record.command.input.environment_variables
        )

    if "remote_metadata" in record_dict:
        record_dict["remote_metadata"]["event_times"] = map_to_list_proto_val(
            record.remote_metadata.event_times
        )
        record_dict["remote_metadata"]["output_file_digests"] = map_to_list(
            record.remote_metadata.output_file_digests
        )
        record_dict["remote_metadata"]["output_directory_digests"] = map_to_list(
            record.remote_metadata.output_directory_digests
        )
        if "rerun_metadata" in record_dict["remote_metadata"]:
            rerun_metadata_map_to_list(
                record_dict["remote_metadata"]["rerun_metadata"],
                record.remote_metadata.rerun_metadata,
            )

    if "local_metadata" in record_dict:
        record_dict["local_metadata"]["event_times"] = map_to_list_proto_val(
            record.local_metadata.event_times
        )
        record_dict["local_metadata"]["environment"] = map_to_list(
            record.local_metadata.environment
        )
        record_dict["local_metadata"]["labels"] = map_to_list(
            record.local_metadata.labels
        )
        if "rerun_metadata" in record_dict["local_metadata"]:
            rerun_metadata_map_to_list(
                record_dict["local_metadata"]["rerun_metadata"],
                record.local_metadata.rerun_metadata,
            )

    return record_dict


class RbeApi(recipe_api.RecipeApi):
    """RemoteExecutionApi contains helper functions for using remote execution
    services via re-client/re-proxy."""

    m: DEPS

    class AbsolutePathPolicy(Enum):
        """This controls how absolute paths are to be treated.

        The choice impacts how reproxy and rewrapper are invoked.

        Choices:
          REJECT: remote commands using local absolute paths will fail.
            rewrapper --canonicalize_working_dir=true.
              This allows cache sharing between different build output
              directories (under exec_root) at the same depth.
            reproxy: no InputPathAbsoluteRoot

          RELATIVIZE: rewrite commands using relative paths, using a wrapper.
            Relative paths are remote-execution friendly, while absolute paths
            will likely fail.  cmake builds are known to use absolute paths.
            Relativized commands are better for caching across build
            environments, but the wrapper script incurs some overhead.
            rewrapper --canonicalize_working_dir=true.
            reproxy: no InputPathAbsoluteRoot

          ALLOW: Force the remote environment to mimic local paths.
            This allows commands with absolute paths to work,
            at the expense of being able to cache across build environments.
            This option can help cmake builds work remotely.
            rewrapper --canonicalize_working_dir=false.
            reproxy: --platform InputPathAbsoluteRoot=exec_root
        """

        REJECT = 1
        RELATIVIZE = 2
        ALLOW = 3

    def __init__(self, props: InputProperties, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        self._reclient_path: config_types.Path | None = None
        self._platform = props.platform
        self._instance = props.instance

        # Default: let commands that use absolute paths fail remote execution.
        # For best caching performance, restrict remote execution commands
        # to use only relative paths.
        self._absolute_path_policy = self.AbsolutePathPolicy.REJECT

        if not self._platform and self._test_data.enabled:
            self._platform = "fake_rbe_platform"
        if not self._instance and self._test_data.enabled:
            self._instance = "fake_rbe_instance"
        self._log_format = props.log_format or "reducedtext"
        self._started = False
        self._jobs = props.jobs

        self._metrics_script_path: str | None = None

    @contextmanager
    def __call__(
        self,
        log_dir: config_types.Path | None = None,
        reclient_path: config_types.Path | None = None,
        config_path: config_types.Path | None = None,
        metrics_script_path: str | None = None,
        absolute_path_policy: RbeApi.AbsolutePathPolicy = AbsolutePathPolicy.REJECT,
    ) -> Iterator[None]:
        """Make context wrapping reproxy start/stop.

        Args:
          log_dir (Path): root build log dir.
          reclient_path (Path): if set, use this Path to reclient tools,
            otherwise, automatically use the Path to a loaded CIPD package.
          config_path (Path): The config file within the checkout.
            In the case of a Fuchsia checkout, this should be set to the path
            referenced by $FUCHSIA_OUT_DIR/rbe_config.json as reported by
            `gn gen`.
          absolute_path_policy (AbsolutePathPolicy): See enum definition.

        Raises:
            StepFailure or InfraFailure if it fails to start/stop.
        """
        if reclient_path:
            self._reclient_path = reclient_path
        else:
            self._reclient_path = self._ensure_reclient_path

        assert self._reclient_path

        # If we do not override this value, then it user-controlled and a
        # malicious user could manipulate the value in the fuchsia.git
        # config file to send requests to a compromised backend (leak).
        assert self._instance, "No RBE backend in builder properties."

        # Save current value of infra_step so we can reset it when we
        # yield back.
        is_infra_step = self.m.context.infra_step

        # Separate invocations of RBE tools should use unique paths to avoid
        # conflicts between log/metric files.
        if log_dir:
            working_dir = log_dir / "rbe"
            self.m.file.ensure_directory("reclient log dir", working_dir)
        else:
            working_dir = self.m.path.mkdtemp(prefix="rbe")

        self._metrics_script_path = metrics_script_path

        saved_absolute_path_policy = self._absolute_path_policy
        self._absolute_path_policy = absolute_path_policy

        with self.m.context(env=self._environment(working_dir), infra_steps=True):
            try:
                self._start(config_path=config_path)
                with self.m.context(infra_steps=is_infra_step):
                    yield
            finally:
                if not self.m.runtime.in_global_shutdown:
                    self._stop(working_dir=working_dir, config_path=config_path)
                self._absolute_path_policy = saved_absolute_path_policy

    @property
    def _ensure_reclient_path(self) -> config_types.Path:
        return self.m.cipd_ensure(
            self.resource("cipd.ensure"),
            "infra/rbe/client/${platform}",
            executable_path="",
        )

    @property
    def _exec_root(self) -> str:
        """Path that contains all files needed for remote execution."""
        return os.path.commonpath(
            [
                str(self.m.path.start_dir),
                str(self.m.path.cache_dir),
            ]
        )

    @property
    def _bootstrap_path(self) -> config_types.Path:
        assert self._reclient_path
        return self._reclient_path / "bootstrap"

    @property
    def _rewrapper_path(self) -> config_types.Path:
        assert self._reclient_path
        return self._reclient_path / "rewrapper"

    def cxx_compiler_wrapper_command(self) -> list[str]:
        command = []

        # Path-relativization is done with a wrapper script.
        # Once reclient supports internal path relativization
        # (b/232261587) we can drop the python wrapper.
        if self._absolute_path_policy == self.AbsolutePathPolicy.RELATIVIZE:
            command += [
                "vpython3",
                "-u",  # unbuffered stdout/stderr
                str(self.resource("relativize_args.py")),
                "--",
            ]

        # Note: the flags here should closely track those used in
        # the Fuchsia project's cxx-remote-wrapper.sh.
        command += [
            str(self._rewrapper_path),
            "--labels=type=compile,compiler=clang,lang=cpp",
            "--exec_strategy=remote_local_fallback",  # better diagnostics
            f"--exec_root={self._exec_root}",
        ]

        # Setting remote mounting paths with the ALLOW option is
        # incompatible with --canonicalize_working_dir.
        if self._absolute_path_policy in {
            self.AbsolutePathPolicy.REJECT,
            self.AbsolutePathPolicy.RELATIVIZE,
        }:
            command += ["--canonicalize_working_dir=true"]

        return command + ["--"]

    def cxx_compiler_wrapper(self) -> config_types.Path:
        # TODO(http://fxbug.dev/107610): cmake has an issue with handling
        # a multi-token command prefix with semicolons.  To workaround this,
        # we stuff a multi-token command prefix into a single shell script.
        generated_script_dir = self.m.path.mkdtemp("cxx-rbe")
        wrapped_command = " ".join(self.cxx_compiler_wrapper_command())
        cxx_wrapper_script_path = generated_script_dir / RECLIENT_CXX_WRAPPER
        wrapper_script_text = f"""#!/bin/sh
exec {wrapped_command} "$@\"
"""
        self.m.file.write_text(
            f"write {RECLIENT_CXX_WRAPPER} script",
            cxx_wrapper_script_path,
            wrapper_script_text,
        )
        self.m.step(
            f"make {RECLIENT_CXX_WRAPPER} executable",
            ["chmod", "+x", cxx_wrapper_script_path],
        )
        return cxx_wrapper_script_path

    @property
    def _policy_platform(self) -> str:
        if self._absolute_path_policy == self.AbsolutePathPolicy.ALLOW:
            return f"{self._platform},InputRootAbsolutePath={self._exec_root}"
        return self._platform

    def _environment(self, working_dir: config_types.Path) -> dict[str, Any]:
        if self.m.properties.get("use_shared_cache"):
            cache_dir = self.m.gce_disk_manager.PD_SSD_CACHE_DIR / "rbe"
        else:
            cache_dir = self.m.path.cache_dir / "rbe"
        deps_cache_dir = cache_dir / "deps"
        self.m.file.ensure_directory("create rbe cache dir", deps_cache_dir)
        # Environment. The source of truth for remote execution configuration
        # is the Fuchsia tree (see $FUCHSIA_OUT_DIR/rbe_config.json). These
        # values are used to modify the configuration in Infrastructure when
        # appropriate. These should not be used to modify the behavior of the
        # build in a meaningful way.
        env = {
            "RBE_service": "remotebuildexecution.googleapis.com:443",
            # Override default instance. Infrastructure uses different RBE
            # backends for different environments.
            "RBE_instance": self._instance,
            # Set deps cache path.
            "RBE_enable_deps_cache": "true",
            "RBE_cache_dir": deps_cache_dir,
            "RBE_deps_cache_max_mb": _DEPS_CACHE_MAX_MB,
            # Set preferred log format for reproxy.
            "RBE_log_format": self._log_format,
            # Set log paths within the task working directory.
            "RBE_log_dir": working_dir,
            "RBE_output_dir": working_dir,
            "RBE_proxy_log_dir": working_dir,
            "RBE_server_address": f"unix://{working_dir / 'reproxy.sock'}",
            "RBE_socket_path": working_dir / "reproxy.sock",
            # Pass build id to rewrapper --invocation_id.
            "RBE_invocation_id": f"bbid:{self.m.buildbucket.build.id}",
            # Use GCE credentials by default. Infrastructure presents an
            # emulated GCE metadata server in all environments for uniformity.
            "RBE_use_application_default_credentials": "false",
            "RBE_use_gce_credentials": "true",
            "RBE_experimental_credentials_helper": "",  # disable, override cfg
        }
        # TODO(fangism): sync docker image with that used in Fuchsia
        if self._policy_platform:
            env["RBE_platform"] = self._policy_platform
        return env

    @property
    def _reproxy_path(self) -> config_types.Path:
        assert self._reclient_path
        return self._reclient_path / "reproxy"

    def _start(self, config_path: config_types.Path | None) -> None:
        """Start reproxy."""
        assert not self._started

        with self.m.step.nest("setup remote execution"):
            cmd = [self._bootstrap_path, f"--re_proxy={self._reproxy_path}"]
            if config_path:
                cmd += [f"--cfg={config_path}"]
            self.m.step("start reproxy", cmd)
            self._started = True

    def _stop(
        self, working_dir: config_types.Path, config_path: config_types.Path | None
    ) -> None:
        """Stop reproxy."""
        with self.m.step.nest("teardown remote execution") as pres:
            cmd = [
                self._bootstrap_path,
                "--shutdown",
                "--fast_log_collection",
                "--async_reproxy_termination",
            ]
            if config_path:
                cmd += [f"--cfg={config_path}"]
            try:
                self.m.step("stop reproxy", cmd)
                self._started = False
            finally:
                # reproxy/rewrapper/bootstrap record various log information in
                # a number of locations. At the time of this implementation,
                # the following log files are used:
                # 1. bootstrap.<INFO|WARNING|ERROR|FATAL> is standard logging
                # for `bootstrap`. Each log file includes more severe logging
                # levels, e.g. bootstrap.WARNING includes WARNING, ERROR & FATAL
                # log messages.
                # 2. rbe_metrics.txt is the text representation of a proto
                # message that describes metrics related to the rbe execution.
                # 3. reproxy.<INFO|WARNING|ERROR|FATAL> is standard logging for
                # `reproxy`. See notes in #1 for more details.
                # 4. reproxy_log.txt is the log file that records all info
                # about all actions that are processed through reproxy.
                # 5. reproxy_outerr.log is merged stderr/stdout of `reproxy`.
                # 6. rewrapper.<INFO|WARNING|ERROR|FATAL> is standard logging
                # for `rewrapper`. See notes in #1 for more details.
                # 7. reproxy-gomaip.<INFO|WARNING|ERROR|FATAL> is logging
                # for `gomaip` which is the input processor used by `reclient`
                # for finding dependencies of `clang` compile invocations.
                #
                # We extract the WARNING log messages for each portion of the
                # local rbe client as well as reproxy stdout/stderr and metrics
                # from the build by default. If further debugging is required,
                # you could increase the verbosity of log messages that we
                # retain in logdog or add the full reproxy_log.txt log file to
                # the list of outputs.
                diagnostic_outputs = [
                    "bootstrap.INFO",
                    "scandeps_server.INFO",
                    "rbe_metrics.txt",
                    "reproxy.INFO",
                    "reproxy-gomaip.INFO",
                    "reproxy_outerr.log",
                    "rewrapper.INFO",
                ]

                for output in diagnostic_outputs:
                    path = working_dir / output
                    # Not all builds use rbe, so it might not exist.
                    self.m.path.mock_add_paths(path)
                    if self.m.path.exists(path):
                        # Read the log so it shows up in Milo for debugging.
                        self.m.file.read_text(f"read {output}", path)

                # summarize RBE metrics to a JSON file that can then
                # be attached to output metadata, and tracked over time.
                # Things to watch for include excessive local fallbacks,
                # and cache misses.
                if self._metrics_script_path:
                    metrics_result = self.m.step(
                        "summarize metrics",
                        [self._metrics_script_path, working_dir],
                        stdout=self.m.json.output(add_json_log=True),
                    )
                    pres.properties["rbe_metrics"] = metrics_result.stdout

                # reproxy also produces a log file of all the actions which
                # it handles including more detailed debugging information
                # useful for debugging.
                rpl_ext = {
                    "text": "rpl",
                    "reducedtext": "rrpl",
                }[self._log_format]
                rpl_file_glob = f"*.{rpl_ext}"
                rpl_paths = self.m.file.glob_paths(
                    name=f"find {rpl_ext} files",
                    source=working_dir,
                    pattern=rpl_file_glob,
                    test_data=[
                        f"reproxy_2021-10-16_22_52_23.{rpl_ext}",
                    ],
                )

                # Upload to CAS for debugging. These files are very large, so
                # uploading to CAS is significantly faster than uploading to
                # Logdog as a recipe would normally do, since it avoids reading
                # the file into memory in recipes.
                if rpl_paths:
                    digest = self.m.cas_util.upload(
                        working_dir,
                        upload_paths=rpl_paths,
                        step_name="upload detailed reproxy logs to cas",
                        # This output property is consumed by scripts in
                        # fuchsia.git that download reproxy logs.
                        output_property="reproxy_logs_cas_digest",
                    )
                    pres.properties["cas_reproxy_log"] = {
                        "instance": self.m.cas.instance,
                        "digest": digest,
                        # Generally there will only be one rpl file.
                        "file": self.m.path.basename(rpl_paths[0]),
                    }

                self._upload_metrics(working_dir=working_dir)
                try:
                    self._upload_logs(working_dir=working_dir)
                except Exception:
                    lines = self.m.utils.traceback_format_exc().splitlines()
                    self.m.step.empty("rbe log upload failure").presentation.logs[
                        "exception"
                    ] = lines

    def _upload_metrics(self, working_dir: config_types.Path) -> None:
        # Skip the upload if it does not have build input information.
        if not self.m.buildbucket.builder_name:
            return

        bq_pb = rbe_metrics.RbeMetrics()
        bq_pb.build_id = str(self.m.buildbucket.build.id)
        bq_pb.builder_name = self.m.buildbucket.builder_name
        bq_pb.created_at.FromDatetime(self.m.time.utcnow())
        bq_pb.instance = self._instance

        path = working_dir / "rbe_metrics.pb"
        self.m.path.mock_add_paths(path)
        if not self.m.path.exists(path):  # pragma: no cover
            return

        stats = self.m.file.read_proto(
            "read rbe_metrics.pb",
            path,
            stats_pb2.Stats,
            codec=self.m.proto.BINARY,
            include_log=False,
            test_proto=stats_pb2.Stats(
                environment=dict(
                    foo="false",
                    bar="42",
                )
            ),
        )

        bq_pb.stats.CopyFrom(stats)

        bq_json_dict = json_format.MessageToDict(
            message=bq_pb, preserving_proto_field_name=True
        )

        stats_compact = self.m.json.dumps(bq_json_dict["stats"])
        stats_readable = self.m.json.dumps(bq_json_dict["stats"], indent=4)
        bq_json_dict["stats"] = stats_compact

        step_result = self.m.bqupload.insert(
            step_name="upload metrics",
            project="fuchsia-engprod-metrics-prod",
            dataset="metrics",
            table="rbe_client_metrics_raw",
            rows=[bq_json_dict],
            # TODO(fxbug.dev/114570): Send alerts to the build team.
            alert_emails=["olivernewman@google.com"],
        )

        step_result.presentation.logs["json.output"] = stats_readable.splitlines()

    def _upload_logs(self, working_dir: config_types.Path) -> None:
        # Skip the upload if it does not have build input information.
        if not self.m.buildbucket.builder_name:
            return

        assert self._reclient_path
        cmd = [
            self._reclient_path / "logdump",
            "--proxy_log_dir",
            working_dir,
            "--output_dir",
            working_dir,
        ]
        self.m.step("convert reproxy command log to binary proto", cmd)

        logs_bin_proto = working_dir / "reproxy_log.pb"
        log_dump = self.m.file.read_proto(
            f"read {self.m.path.basename(logs_bin_proto)}",
            logs_bin_proto,
            log_pb2.LogDump,
            codec=self.m.proto.BINARY,
            include_log=False,
            test_proto=log_pb2.LogDump(),
        )
        if not log_dump.records:
            return

        rows = [
            {"action": self.m.json.dumps(record_to_bq_dict(record))}
            for record in log_dump.records
        ]
        self.m.bqupload.insert(
            step_name="upload logs",
            project="fuchsia-engprod-metrics-prod",
            dataset="metrics",
            table="rbe_client_command_logs_raw",
            rows=rows,
        ).presentation.step_text = pluralize("row", rows)

    @property
    def jobs(self) -> int:
        """Returns number of jobs for parallel build using remote building."""
        if self._jobs:
            return self._jobs
        # Based on measurements, anything beyond 10*cpu_count won't improve
        # build speed. For safety, set an upper limit of 1000.
        return min(10 * self.m.platform.cpu_count, 1000)

    @property
    def is_supported(self) -> bool:
        return (
            self.m.platform.arch == "intel"
            and self.m.platform.bits == 64
            and self.m.platform.is_linux
        )
