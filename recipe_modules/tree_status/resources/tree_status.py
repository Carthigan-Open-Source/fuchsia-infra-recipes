#!/usr/bin/env vpython3
# Copyright 2020 The Fuchsia Authors. All rights reserved.
# Use of this source code is governed by a BSD-style license that can be
# found in the LICENSE file.

# [VPYTHON:BEGIN]
# python_version: "3.8"
# wheel: <
#   name: "infra/python/wheels/pyasn1_modules-py3"
#   version: "version:0.2.8"
# >
# wheel: <
#   name: "infra/python/wheels/cachetools-py3"
#   version: "version:4.2.2"
# >
# wheel: <
#   name: "infra/python/wheels/six-py3"
#   version: "version:1.15.0"
# >
# wheel: <
#   name: "infra/python/wheels/pyasn1-py3"
#   version: "version:0.4.8"
# >
# wheel: <
#   name: "infra/python/wheels/certifi-py3"
#   version: "version:2020.4.5.1"
# >
# wheel: <
#   name: "infra/python/wheels/rsa-py3"
#   version: "version:4.7.2"
# >
# wheel: <
#   name: "infra/python/wheels/idna-py3"
#   version: "version:2.8"
# >
# wheel: <
#   name: "infra/python/wheels/chardet-py3"
#   version: "version:4.0.0"
# >
# wheel: <
#   name: "infra/python/wheels/urllib3-py3"
#   version: "version:1.26.4"
# >
# wheel: <
#   name: "infra/python/wheels/requests-py3"
#   version: "version:2.25.1"
# >
# wheel: <
#   name: "infra/python/wheels/google-auth-py3"
#   version: "version:2.6.0"
# >
# [VPYTHON:END]

"""Get and set the status of the Fuchsia tree.

Fetch tree status (prints results to stdout):
  ./tree_status.py fuchsia.stem-status.appspot.com get
  > {"general_state": "closed", "message": "tree is closed :(", ...}

Update tree status:
  ./tree_status.py fuchsia-stem-status.appspot.com set 'tree is closed'
    --username someuser --password pas$$w0rd
  > OK
"""

import argparse
import warnings
import contextlib
import http.client
import urllib.parse
import requests
import json

from google.auth.transport.requests import Request
from google.oauth2 import id_token

CLIENT_ID = "934372038455-7im3j9ajv1t5tgoa3ap8c6eevuk7gqmp.apps.googleusercontent.com"


def main():
    parser = argparse.ArgumentParser(description="Get and set tree status.")
    parser.add_argument("hostname", help="Hostname for the status page")

    subparsers = parser.add_subparsers(help="Subcommands", required=True)

    get_parser = subparsers.add_parser("get", help="Get the tree status")
    get_parser.set_defaults(func=get_status)

    set_parser = subparsers.add_parser("set", help="Set the tree status")
    set_parser.set_defaults(func=set_status)
    set_parser.add_argument("message", help="Message to set as tree status")
    set_parser.add_argument(
        "--username", help="Username to use for setting the status", required=True
    )
    set_parser.add_argument(
        "--password", help="Password for accessing tree status page", required=True
    )
    set_parser.add_argument(
        "--state", help="State to set (if not inferred from message)"
    )
    set_parser.add_argument("--monorail_id", help="Monorail ID to filed bug")
    set_parser.add_argument(
        "--dry_run", help="Don't POST to endpoints, just print out intended request"
    )

    args = parser.parse_args()
    return args.func(args)


def get_status(args):
    print(make_request(args.hostname, "/current?format=json"))


def set_status(args):
    params = {
        "message": args.message,
        "username": args.username,
        "password": args.password,
    }

    print(make_request(args.hostname, "/status", "POST", params, dry_run=args.dry_run))

    try:
        # TODO(b/267492263): Make this point to the launched URL.
        # This should print the UUID of the created status.
        print(
            make_iap_request(
                "https://cflewis-tree-status-auth.appspot.com/status",
                CLIENT_ID,
                "POST",
                json.dumps(
                    {
                        "user": args.username,
                        "message": args.message,
                        "state": args.state,
                        "monorail_id": args.monorail_id,
                    }
                ),
                dry_run=args.dry_run,
            )
        )
    except Exception as e:
        warnings.warn(str(e))


def make_request(url, path, method="GET", params=None, dry_run=False):
    # Pylint can't tell that `closing()` returns the same thing as the function
    # that it wraps.
    # pylint: disable=no-member
    with contextlib.closing(http.client.HTTPSConnection(url)) as conn:
        encoded_params = urllib.parse.urlencode(params) if params else ""
        if dry_run:
            print(f"{method} {path} {encoded_params}")
            return ""

        conn.request(method, path, encoded_params)
        response = conn.getresponse()
        if response.status >= 300:
            raise Exception(
                f"bad response status {int(response.status)}: {response.reason}"
            )
        return response.read().decode()
    # pylint: enable=no-member


# This code is largely a cut and paste from
# https://cloud.google.com/iap/docs/authentication-howto#obtaining_an_oidc_token_for_the_default_service_account
def make_iap_request(
    url,
    client_id,
    method,
    body,
    dry_run=False,
    **kwargs,
):
    """Makes a request to an application protected by Identity-Aware Proxy.

    Args:
      url: The Identity-Aware Proxy-protected URL to fetch.
      client_id: The client ID used by Identity-Aware Proxy.
      method: The request method to use
              ('GET', 'OPTIONS', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE')
      **kwargs: Any of the parameters defined for the request function:
                https://github.com/requests/requests/blob/master/requests/api.py
                If no timeout is provided, it is set to 90 by default.

    Returns:
      The page body, or raises an exception if the page couldn't be retrieved.
    """
    kwargs.setdefault("timeout", 90)

    open_id_connect_token = "unknown"
    try:
        # Obtain an OpenID Connect (OIDC) token from metadata server or using service
        # account. This won't work locally.
        # TODO(cflewis): Find out why this doesn't work locally.
        # GOOGLE_APPLICATION_CREDENTIALS/gcloud should work but they don't appear to be used.
        open_id_connect_token = id_token.fetch_id_token(Request(), client_id)
    except:  # pylint: disable=bare-except
        warnings.warn("Unable to get default credentials")

    headers = {
        "Authorization": "Bearer {}".format(open_id_connect_token),
        "Content-Type": "application/json",
    }

    if dry_run:
        print(f"{method} {url} {headers} {kwargs} {body}")
        return ""

    # Fetch the Identity-Aware Proxy-protected URL, including an
    # Authorization header containing "Bearer " followed by a
    # Google-issued OpenID Connect token for the service account.
    resp = requests.request(method, url, data=body, headers=headers, **kwargs)
    if resp.status_code == 403:
        raise Exception(
            "Service account does not have permission to "
            "access the IAP-protected application."
        )
    if resp.status_code != 200:
        raise Exception(
            "Bad response from application: {!r} / {!r} / {!r}".format(
                resp.status_code, resp.headers, resp.text
            )
        )

    return resp.text


if __name__ == "__main__":
    main()
