# Product Idea

## The problem
A small technology-news page needs a steady flow of timely stories, but manual discovery, checking, caption writing, and asset sourcing take time. The owner has no budget and wants to operate the system from an Android phone without keeping a computer online.

## The solution
Use GitHub Actions as a scheduled cloud runner. Collect public RSS/Atom feeds, score and deduplicate stories, then create a compact editorial review queue. An optional free-tier AI API can draft captions, but the core collector must work without AI.

## Intended audience
The owner/editor of The Tech Brief.

## MVP success criteria
- Scheduled cloud workflow runs without a personal device.
- Feed failures are reported rather than silently ignored.
- Story candidates link to their original sources.
- A Markdown report is easy to read on a phone.
- AI is optional and never treated as a fact-checking authority.
- The owner retains final editorial and publishing control.

## Out of scope for MVP
- Automatic Facebook posting.
- Guaranteed verification of every claim.
- Copyright clearance for images.
- Paid hosting or paid APIs.
- High-frequency real-time monitoring.
