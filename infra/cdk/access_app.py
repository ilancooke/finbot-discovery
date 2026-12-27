"""Installer-only, offline delivery access synthesis entry point."""
import argparse
import json
from pathlib import Path
from aws_cdk import App, Environment
from delivery_access import DeliveryAccessStack


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args = parser.parse_args()
    setup = json.loads(args.config.read_text())
    app = App(outdir=str(args.output))
    DeliveryAccessStack(app,'finbot-filings-delivery-access',setup=setup,
                        env=Environment(account=setup['account'],region=setup['region']))
    app.synth()


if __name__ == '__main__':
    main()
