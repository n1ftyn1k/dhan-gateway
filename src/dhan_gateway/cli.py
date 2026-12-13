"""`dhan-token`: manage the DhanHQ access token from the shell.

Shares the token store (DATABASE_URL) with the gateway, so run it with the
same environment / working directory.

    dhan-token status    # JSON token status (never prints the token)
    dhan-token renew     # generate a fresh token via TOTP + PIN and store it
    dhan-token get       # print the active token to stdout, for scripting
"""

import argparse
import json
import logging
import sys


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='dhan-token', description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('status', help='show token status as JSON (does not print the token)')
    sub.add_parser('renew', help='generate a fresh token via TOTP + PIN and store it')
    sub.add_parser('get', help='print the active access token to stdout')
    args = parser.parse_args(argv)

    # Keep stdout clean for `get`; logs go to stderr. Warnings only, whatever LOG_LEVEL says.
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    logging.getLogger('urllib3').setLevel(logging.WARNING)

    from dhan_gateway.config import get_config
    from dhan_gateway.database import get_active_token, init_database
    from dhan_gateway.token_manager import token_manager

    if not get_config().DHANHQ_CLIENT_ID:
        print("dhan-token: DHANHQ_CLIENT_ID is not set", file=sys.stderr)
        return 2
    if not init_database():
        print("dhan-token: could not open the token store (check DATABASE_URL)", file=sys.stderr)
        return 2

    if args.command == 'status':
        status = token_manager.get_status()
        print(json.dumps(status, indent=2))
        return 0 if status.get('is_valid') else 1

    if args.command == 'renew':
        result = token_manager.renew_token()
        if result.get('success'):
            print(f"Token renewed. Expires at {result['expires_at']}", file=sys.stderr)
            return 0
        print(f"dhan-token: renewal failed: {result.get('error')}", file=sys.stderr)
        return 1

    token = get_active_token()
    if token is None:
        print("dhan-token: no valid token (run `dhan-token renew`)", file=sys.stderr)
        return 1
    print(token.access_token)
    return 0


if __name__ == '__main__':
    sys.exit(main())
