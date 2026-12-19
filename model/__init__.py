"""Autoencoder payload: network definition, preprocessing and the model snapshot.

The same package is used for training (container A) and for loading a snapshot
(container B), so both sides run identical code. Run scripts from the repo root:
    python -m model.train
"""
