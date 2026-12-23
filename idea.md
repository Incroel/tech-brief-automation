# Product Idea

## The problem

A small technology-news page needs a steady flow of timely stories, but
manual discovery, checking, caption writing, and asset sourcing take
time. The maintainer has no budget and wants to operate the system from
a phone without keeping a computer online.

## The solution

Use GitHub Actions as a scheduled cloud runner. Collect public RSS/Atom
feeds, score and deduplicate stories, then create a compact editorial
review queue. An optional free-tier AI API drafts captions and gates
quality, but the core collector works without AI.

## Intended audience

The owner/editor of The Tech Brief, and other small pages or curators
who want the same $0-first automation (non-commercial use; see
`LICENSE`).

## Status

Shipped and operating: near-real-time discovery via a Cloudflare
detector Worker, a pending queue with corroboration, breaking/regular
publishing lanes, AI-gated photo posts to Facebook, and cache-persisted
runtime state — all on free tiers with no always-on host.

## Out of scope

- Guaranteed verification of every claim (the AI gate rejects
  unverifiable items; it does not certify them).
- Copyright clearance for publisher images (posts credit the publisher;
  reuse rights remain theirs).
- Paid hosting or paid APIs as hard dependencies.
- Sub-minute real-time monitoring.
