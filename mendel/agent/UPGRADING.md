# Mendel upgrade notes (for agents)

After the researcher upgrades mendel and runs `mendel init`, the SessionStart
hook tells you which versions below are new for this project. For each one:
explain what's new in two or three plain sentences, offer the setup steps and do
them together, then run `mendel check-update --ack`. Don't paste this file at
them.

## v0.2.0: Datasets

**What's new.** The workbench keeps a card for every dataset, in `datasets/`:
where the data came from, when it was downloaded or received, who added it,
its license, and what's in it. Cards show up in a new Datasets section of the
sidebar, with warnings for anything incomplete. When the researcher gives you
data or asks for some, you create the card (see `.mendel/DATASETS.md`). If a
notebook reads a file that has no card, mendel warns and records a TODO card.

**Setup, with the researcher:**
1. Check who they are: `mendel datasets researcher`. If it's wrong or unknown,
   ask their name and save it with `mendel datasets researcher "NAME"` (it is
   used for `added_by`).
2. Run `mendel datasets adopt` to draft TODO cards for data already in the
   project (it looks in `data/`, `raw/`, `input/`, `inputs/` and `datasets/`;
   pass other folders as arguments). Nothing is moved.
3. Go through the TODO cards with them: where each came from, when, and who
   added it. Offer to do the rest later if there are many; `mendel datasets
   check` lists what's left.
4. Ask whether `datasets/` should be committed to git (cards always should;
   data under 15 MB usually can be).
