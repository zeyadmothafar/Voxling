# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

<!-- The schema only allows web, ios, android or adaptive. Voxling is a native
Windows desktop app (Python, PySide6 widgets painted with QPainter). There is
no browser, HTML or CSS anywhere in it. -->

## Stack

Python 3.11, PySide6 (Qt 6) widgets painted with QPainter, Win32 through ctypes.
Windows 10 version 2004 or newer, and Windows 11. Decided before this record.

## Users

Everyday Windows users, not developers. They want to talk to their PC and have
it do things: open, find, fill in, click, explain. They are at their own
computer, usually with other apps in front of them, and they do not know what a
model, an API or a token is. (Confirmed by the owner, 15 December 2026.)

## Product Purpose

Voxling is a voice-and-screen agent. You talk to it the
way you talk to a person; it sees your screen and acts on it. Success is a
person saying what they want in their own words and watching it happen, without
touching a setting.

## Positioning

A live conversation, not a command box: Voxling listens continuously, hears when
you start and stop speaking, answers aloud, can be interrupted, and works on
the real desktop while you keep talking. Open source, with the user's own key.

## Operating Context

- Lives in the system tray and on top of whatever the user is doing.
- One Gemini key powers everything: the live conversation, the checks and the
  longer jobs.
- A Live conversation starts and stops with a shortcut or a click on the orb,
  and ends itself after about a minute of silence, because it costs money while
  it listens.
- Works by typing too, for when talking is not possible.

## Capabilities and Constraints

- Acts on its own, including with the real mouse and keyboard, and stops to ask
  only before risky steps: sending, deleting, paying, entering passwords. The
  answer can be spoken.
- Esc twice stops everything, always.
- Never appears in its own screenshots.
- Must stay light enough to sit on top of other apps all day.
- The interface is in English; speech and on-screen text work in any language,
  including right-to-left.

## Brand Commitments

- Name: Voxling. Accent: the logo orange (#FE5014; deeper #C23F0C behind white text). The orb is that orange as light: a clear glass ball with molten orange liquid inside, whose motion and marks show state.
- Visual direction set by the owner: liquid glass, with animation.
- Plain words. No jargon in anything a user reads.

## Evidence on Hand

- A working app with about 2,400 automated tests and a scripted practice run.
- No real-model run, no user research, no testimonials. None may be invented.

## Product Principles

1. It is a presence, not a window: the screen belongs to the user's work.
2. Say what is happening, in plain words, at the moment it happens.
3. The user can always stop it and always sees what it is about to do.
4. One key, one button: nothing to configure before the first conversation.

## Accessibility & Inclusion

Text on glass must stay readable over any desktop (4.5:1 for body text).
Motion follows the Windows "Show animations" setting. Everything reachable by
keyboard.
