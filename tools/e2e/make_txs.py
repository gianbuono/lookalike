"""Two real transactions for the example wallet, as base64: an Approve (must be stopped) and a tiny transfer."""
import base64
import json

from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.system_program import TransferParams, transfer
from solders.transaction import VersionedTransaction

from lookalike.solana_tx import TOKEN_PROGRAM, ata

W = Pubkey.from_string("8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS")
OTHER = Pubkey.from_string("D1XkpG4C34xGrtwiEDL6evUBVRwy8U2PwmjV73Dp2vyt")
USDC = Pubkey.from_string("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v")


def b64(*ixs):
    m = MessageV0.try_compile(W, list(ixs), [], Hash.default())
    return base64.b64encode(bytes(VersionedTransaction.populate(m, [Signature.default()]))).decode()


approve = Instruction(TOKEN_PROGRAM, bytes([4]) + (10**6).to_bytes(8, "little"),
                      [AccountMeta(ata(W, USDC, TOKEN_PROGRAM), False, True), AccountMeta(OTHER, False, False), AccountMeta(W, True, False)])
print(json.dumps({"approve": b64(approve), "transfer": b64(transfer(TransferParams(from_pubkey=W, to_pubkey=OTHER, lamports=1000)))}))
