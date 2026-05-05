#!/usr/bin/env python3
"""Gmail CLI tool — read, search, send, reply, forward, delete, archive, label."""

import base64
import json
import os
import sys
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from rich.console import Console
from rich.table import Table
from rich import print as rprint

SCOPES = ["https://mail.google.com/"]
TOKEN_FILE = "token.json"
CREDS_FILE = "credentials.json"

console = Console()


def get_service():
    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CREDS_FILE):
                console.print(
                    f"[red]Missing {CREDS_FILE}. Download it from Google Cloud Console.[/red]\n"
                    "See: https://console.cloud.google.com/apis/credentials"
                )
                sys.exit(1)
            flow = InstalledAppFlow.from_client_secrets_file(CREDS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
    return build("gmail", "v1", credentials=creds)


def decode_body(payload):
    """Recursively extract plain-text body from a message payload."""
    if payload.get("mimeType") == "text/plain":
        data = payload.get("body", {}).get("data", "")
        return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
    for part in payload.get("parts", []):
        result = decode_body(part)
        if result:
            return result
    return ""


def get_header(headers, name):
    for h in headers:
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


# ── List emails ──────────────────────────────────────────────────────────────

def list_emails(service, query="", max_results=10, label="INBOX"):
    q = query or f"label:{label}"
    results = service.users().messages().list(
        userId="me", q=q, maxResults=max_results
    ).execute()
    messages = results.get("messages", [])
    if not messages:
        console.print("[yellow]No messages found.[/yellow]")
        return

    table = Table(show_header=True, header_style="bold cyan")
    table.add_column("#", width=3)
    table.add_column("ID", width=18)
    table.add_column("From", width=30)
    table.add_column("Subject", width=50)
    table.add_column("Date", width=20)

    for i, msg in enumerate(messages, 1):
        m = service.users().messages().get(
            userId="me", id=msg["id"], format="metadata",
            metadataHeaders=["From", "Subject", "Date"]
        ).execute()
        hdrs = m.get("payload", {}).get("headers", [])
        table.add_row(
            str(i),
            msg["id"],
            get_header(hdrs, "From")[:30],
            get_header(hdrs, "Subject")[:50],
            get_header(hdrs, "Date")[:20],
        )
    console.print(table)


# ── Read email ───────────────────────────────────────────────────────────────

def read_email(service, message_id):
    msg = service.users().messages().get(
        userId="me", id=message_id, format="full"
    ).execute()
    hdrs = msg.get("payload", {}).get("headers", [])
    console.print(f"[bold]From:[/bold]    {get_header(hdrs, 'From')}")
    console.print(f"[bold]To:[/bold]      {get_header(hdrs, 'To')}")
    console.print(f"[bold]Subject:[/bold] {get_header(hdrs, 'Subject')}")
    console.print(f"[bold]Date:[/bold]    {get_header(hdrs, 'Date')}")
    console.print("─" * 60)
    body = decode_body(msg.get("payload", {}))
    console.print(body or "[italic](no plain-text body)[/italic]")
    return msg


# ── Search emails ────────────────────────────────────────────────────────────

def search_emails(service, query, max_results=10):
    list_emails(service, query=query, max_results=max_results)


# ── Send email ───────────────────────────────────────────────────────────────

def send_email(service, to, subject, body, cc="", bcc=""):
    msg = MIMEMultipart()
    msg["To"] = to
    msg["Subject"] = subject
    if cc:
        msg["Cc"] = cc
    if bcc:
        msg["Bcc"] = bcc
    msg.attach(MIMEText(body, "plain"))
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    result = service.users().messages().send(
        userId="me", body={"raw": raw}
    ).execute()
    console.print(f"[green]Sent! Message ID: {result['id']}[/green]")
    return result


# ── Reply ────────────────────────────────────────────────────────────────────

def reply_email(service, message_id, body):
    orig = service.users().messages().get(
        userId="me", id=message_id, format="full"
    ).execute()
    hdrs = orig.get("payload", {}).get("headers", [])
    to = get_header(hdrs, "From")
    subject = get_header(hdrs, "Subject")
    if not subject.lower().startswith("re:"):
        subject = "Re: " + subject
    thread_id = orig.get("threadId")

    msg = MIMEMultipart()
    msg["To"] = to
    msg["Subject"] = subject
    msg["In-Reply-To"] = get_header(hdrs, "Message-ID")
    msg["References"] = get_header(hdrs, "Message-ID")
    msg.attach(MIMEText(body, "plain"))
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    result = service.users().messages().send(
        userId="me", body={"raw": raw, "threadId": thread_id}
    ).execute()
    console.print(f"[green]Reply sent! Message ID: {result['id']}[/green]")
    return result


# ── Forward ──────────────────────────────────────────────────────────────────

def forward_email(service, message_id, to, extra_note=""):
    orig = service.users().messages().get(
        userId="me", id=message_id, format="full"
    ).execute()
    hdrs = orig.get("payload", {}).get("headers", [])
    orig_from = get_header(hdrs, "From")
    orig_date = get_header(hdrs, "Date")
    orig_subject = get_header(hdrs, "Subject")
    orig_body = decode_body(orig.get("payload", {}))

    fwd_body = (
        f"{extra_note}\n\n"
        "---------- Forwarded message ----------\n"
        f"From: {orig_from}\n"
        f"Date: {orig_date}\n"
        f"Subject: {orig_subject}\n\n"
        f"{orig_body}"
    )
    subject = "Fwd: " + orig_subject if not orig_subject.lower().startswith("fwd:") else orig_subject
    return send_email(service, to=to, subject=subject, body=fwd_body)


# ── Delete ───────────────────────────────────────────────────────────────────

def delete_email(service, message_id):
    service.users().messages().trash(userId="me", id=message_id).execute()
    console.print(f"[yellow]Message {message_id} moved to Trash.[/yellow]")


# ── Archive ──────────────────────────────────────────────────────────────────

def archive_email(service, message_id):
    service.users().messages().modify(
        userId="me", id=message_id,
        body={"removeLabelIds": ["INBOX"]}
    ).execute()
    console.print(f"[green]Message {message_id} archived.[/green]")


# ── Labels ───────────────────────────────────────────────────────────────────

def list_labels(service):
    result = service.users().labels().list(userId="me").execute()
    for lbl in result.get("labels", []):
        console.print(f"  {lbl['id']:40s} {lbl['name']}")


def add_label(service, message_id, label_name):
    labels = service.users().labels().list(userId="me").execute().get("labels", [])
    label_id = next((l["id"] for l in labels if l["name"] == label_name), None)
    if not label_id:
        new_label = service.users().labels().create(
            userId="me", body={"name": label_name}
        ).execute()
        label_id = new_label["id"]
    service.users().messages().modify(
        userId="me", id=message_id,
        body={"addLabelIds": [label_id]}
    ).execute()
    console.print(f"[green]Label '{label_name}' added to {message_id}.[/green]")


def remove_label(service, message_id, label_name):
    labels = service.users().labels().list(userId="me").execute().get("labels", [])
    label_id = next((l["id"] for l in labels if l["name"] == label_name), None)
    if not label_id:
        console.print(f"[red]Label '{label_name}' not found.[/red]")
        return
    service.users().messages().modify(
        userId="me", id=message_id,
        body={"removeLabelIds": [label_id]}
    ).execute()
    console.print(f"[yellow]Label '{label_name}' removed from {message_id}.[/yellow]")


# ── Mark read/unread ─────────────────────────────────────────────────────────

def mark_read(service, message_id):
    service.users().messages().modify(
        userId="me", id=message_id,
        body={"removeLabelIds": ["UNREAD"]}
    ).execute()
    console.print(f"[green]Marked as read.[/green]")


def mark_unread(service, message_id):
    service.users().messages().modify(
        userId="me", id=message_id,
        body={"addLabelIds": ["UNREAD"]}
    ).execute()
    console.print(f"[yellow]Marked as unread.[/yellow]")


# ── Profile ──────────────────────────────────────────────────────────────────

def get_profile(service):
    profile = service.users().getProfile(userId="me").execute()
    console.print(f"[bold]Email:[/bold]         {profile['emailAddress']}")
    console.print(f"[bold]Total messages:[/bold] {profile['messagesTotal']}")
    console.print(f"[bold]Total threads:[/bold]  {profile['threadsTotal']}")


# ── CLI ──────────────────────────────────────────────────────────────────────

def usage():
    console.print("""
[bold cyan]Gmail Tool[/bold cyan]

[bold]Usage:[/bold]
  python gmail_tool.py <command> [args]

[bold]Commands:[/bold]
  profile                          Show account info
  list [query] [max]               List inbox (or search with query)
  read <message_id>                Read a message
  search <query> [max]             Search messages
  send <to> <subject> <body>       Send a new email
  reply <message_id> <body>        Reply to a message
  forward <message_id> <to> [note] Forward a message
  delete <message_id>              Move to trash
  archive <message_id>             Archive (remove from inbox)
  labels                           List all labels
  label-add <message_id> <label>   Add a label
  label-rm <message_id> <label>    Remove a label
  mark-read <message_id>           Mark as read
  mark-unread <message_id>         Mark as unread
""")


def main():
    args = sys.argv[1:]
    if not args:
        usage()
        return

    try:
        service = get_service()
        cmd = args[0]

        if cmd == "profile":
            get_profile(service)
        elif cmd == "list":
            query = args[1] if len(args) > 1 else ""
            max_r = int(args[2]) if len(args) > 2 else 10
            list_emails(service, query=query, max_results=max_r)
        elif cmd == "read":
            read_email(service, args[1])
        elif cmd == "search":
            query = args[1]
            max_r = int(args[2]) if len(args) > 2 else 10
            search_emails(service, query, max_results=max_r)
        elif cmd == "send":
            send_email(service, to=args[1], subject=args[2], body=args[3])
        elif cmd == "reply":
            reply_email(service, message_id=args[1], body=args[2])
        elif cmd == "forward":
            note = args[3] if len(args) > 3 else ""
            forward_email(service, message_id=args[1], to=args[2], extra_note=note)
        elif cmd == "delete":
            delete_email(service, args[1])
        elif cmd == "archive":
            archive_email(service, args[1])
        elif cmd == "labels":
            list_labels(service)
        elif cmd == "label-add":
            add_label(service, args[1], args[2])
        elif cmd == "label-rm":
            remove_label(service, args[1], args[2])
        elif cmd == "mark-read":
            mark_read(service, args[1])
        elif cmd == "mark-unread":
            mark_unread(service, args[1])
        else:
            console.print(f"[red]Unknown command: {cmd}[/red]")
            usage()
    except HttpError as e:
        console.print(f"[red]Gmail API error: {e}[/red]")
    except IndexError:
        console.print("[red]Missing argument for command.[/red]")
        usage()


if __name__ == "__main__":
    main()
