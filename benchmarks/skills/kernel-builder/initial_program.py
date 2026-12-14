"""
Initial KernelBuilder for the VLIW SIMD tree-traversal benchmark.

This is a self-contained starting point that vectorizes across VLEN=8 lanes
and uses a greedy in-order VLIW packer.

Key optimization opportunities:
1. VLIW: Pack multiple operations per cycle (up to 12 ALU, 6 VALU, 2 load, 2 store, 1 flow)
2. SIMD: Use vector operations (VLEN=8) to process 8 elements at once
3. Interleaving / pipelining: Overlap loads and VALU compute across multiple vector batches
4. Top-of-tree caching: Preload shallow tree levels into scratch to eliminate gather loads
5. Algebraic hash lowering: Fold (val + c) + (val << k) into valu multiply_add
6. Dependency-aware list scheduling across independent operations

Reference performance (forest_height=10, n_nodes=2047, batch_size=256, rounds=16):
- Naive scalar baseline: ~147,734 cycles
- Best known: ~1,363 cycles (~108x speedup)
"""

from dataclasses import dataclass

# Constants for the VLIW SIMD machine
SCRATCH_SIZE = 1536

# Hash function stages: (op1, val1, op2, op3, val3)
# Each stage computes: val = op2(op1(val, val1), op3(val, val3))
HASH_STAGES = [
    ("+", 0x7ED55D16, "+", "<<", 12),
    ("^", 0xC761C23C, "^", ">>", 19),
    ("+", 0x165667B1, "+", "<<", 5),
    ("+", 0xD3A2646C, "^", "<<", 9),
    ("+", 0xFD7046C5, "+", "<<", 3),
    ("^", 0xB55A4F09, "^", ">>", 16),
]


@dataclass
class DebugInfo:
    """Debug information for the simulator."""

    scratch_map: dict[int, tuple[str, int]]


class KernelBuilder:
    """
    Kernel builder for the VLIW SIMD machine.

    Builds a program (list of instruction dicts) implementing the tree
    traversal algorithm. Each instruction maps engine names to lists of
    operation tuples.

    Engines and slot limits per cycle:
    - alu: 12 scalar operations
    - valu: 6 vector operations (each on VLEN=8 elements)
    - load: 2 memory reads
    - store: 2 memory writes
    - flow: 1 control flow operation
    """

    def __init__(self):
        self.instrs = []
        self.scratch = {}
        self.scratch_debug = {}
        self.scratch_ptr = 0
        self.const_map = {}
        self.const_vec_map = {}
        self.pending_slots = []

    def debug_info(self):
        """Return debug info for the simulator."""
        return DebugInfo(scratch_map=self.scratch_debug)

    def build(self, slots, vliw=False):
        """
        Pack a list of (engine, operation) tuples into VLIW instructions.

        Greedy in-order packer that enforces RAW/WAW safety within each
        instruction bundle.
        """
        instrs = []
        limits = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}

        def rw_for_slot(engine: str, slot: tuple):
            """Return (reads: set, writes: set) scratch indices for the slot."""
            reads = set()
            writes = set()
            if engine == "alu":
                _, dst, a, b = slot
                reads.update([a, b])
                writes.add(dst)
            elif engine == "load":
                op = slot[0]
                if op == "load":
                    _, dst, addr = slot
                    reads.add(addr)
                    writes.add(dst)
                elif op == "load_offset":
                    _, dst, addr, offset = slot
                    reads.add(addr + offset)
                    writes.add(dst + offset)
                elif op == "vload":
                    _, dst, addr = slot
                    reads.add(addr)
                    writes.update(range(dst, dst + 8))
                elif op == "const":
                    _, dst, _ = slot
                    writes.add(dst)
                else:
                    try:
                        _, dst, addr = slot
                        reads.add(addr)
                        writes.add(dst)
                    except Exception:
                        pass
            elif engine == "store":
                op = slot[0]
                if op == "store":
                    _, addr, src = slot
                    reads.update([addr, src])
                elif op == "vstore":
                    _, addr, src = slot
                    reads.add(addr)
                    reads.update(range(src, src + 8))
                else:
                    try:
                        _, addr, src = slot
                        reads.update([addr, src])
                    except Exception:
                        pass
            elif engine == "flow":
                op = slot[0]
                if op == "select":
                    _, dst, cond, a, b = slot
                    reads.update([cond, a, b])
                    writes.add(dst)
                elif op == "vselect":
                    _, dst, cond, a, b = slot
                    reads.update(range(cond, cond + 8))
                    reads.update(range(a, a + 8))
                    reads.update(range(b, b + 8))
                    writes.update(range(dst, dst + 8))
                elif op == "add_imm":
                    _, dst, a, _ = slot
                    reads.add(a)
                    writes.add(dst)
                elif op == "trace_write":
                    _, val = slot
                    reads.add(val)
                elif op in ("cond_jump", "cond_jump_rel"):
                    _, cond, _ = slot
                    reads.add(cond)
                elif op == "jump_indirect":
                    _, addr = slot
                    reads.add(addr)
                elif op == "coreid":
                    _, dst = slot
                    writes.add(dst)
            elif engine == "valu":
                op = slot[0]
                if op == "vbroadcast":
                    _, dst, src = slot
                    reads.add(src)
                    writes.update(range(dst, dst + 8))
                elif op == "multiply_add":
                    _, dst, a, b, c = slot
                    reads.update(range(a, a + 8))
                    reads.update(range(b, b + 8))
                    reads.update(range(c, c + 8))
                    writes.update(range(dst, dst + 8))
                else:
                    try:
                        _, dst, a, b = slot
                        reads.update(range(a, a + 8))
                        reads.update(range(b, b + 8))
                        writes.update(range(dst, dst + 8))
                    except Exception:
                        pass
            return reads, writes

        i = 0
        n = len(slots)
        while i < n:
            instr = {}
            used = {"alu": 0, "valu": 0, "load": 0, "store": 0, "flow": 0}
            curr_reads = set()
            curr_writes = set()
            j = i
            while j < n:
                engine, slot = slots[j]
                if used.get(engine, 0) >= limits.get(engine, 0):
                    break
                reads, writes = rw_for_slot(engine, slot)
                if reads & curr_writes:
                    break
                if writes & curr_writes:
                    break
                instr.setdefault(engine, []).append(slot)
                used[engine] = used.get(engine, 0) + 1
                curr_reads |= reads
                curr_writes |= writes
                j += 1
            if i == j:
                engine, slot = slots[i]
                instr.setdefault(engine, []).append(slot)
                i += 1
            else:
                i = j
            instrs.append(instr)
        return instrs

    def add(self, engine, slot):
        """Queue a single operation slot for later VLIW packing."""
        self.pending_slots.append((engine, slot))

    def alloc_scratch(self, name=None, length=1):
        """Allocate scratchpad words."""
        addr = self.scratch_ptr
        if name is not None:
            self.scratch[name] = addr
            self.scratch_debug[addr] = (name, length)
        self.scratch_ptr += length
        assert self.scratch_ptr <= SCRATCH_SIZE, "Out of scratch space"
        return addr

    def scratch_const(self, val, name=None):
        """Load a scalar constant into scratchpad, reusing if already loaded."""
        if val not in self.const_map:
            addr = self.alloc_scratch(name)
            self.add("load", ("const", addr, val))
            self.const_map[val] = addr
        return self.const_map[val]

    def build_hash(self, val_hash_addr, tmp1, tmp2, round_idx, item_idx):
        """Build scalar ALU slots for the 6-stage hash function."""
        slots = []
        for op1, val1, op2, op3, val3 in HASH_STAGES:
            slots.append(("alu", (op1, tmp1, val_hash_addr, self.scratch_const(val1))))
            slots.append(("alu", (op3, tmp2, val_hash_addr, self.scratch_const(val3))))
            slots.append(("alu", (op2, val_hash_addr, tmp1, tmp2)))
        return slots

    def scratch_const_vector(self, val, name=None):
        """Create or reuse a vbroadcasted vector constant."""
        if val not in self.const_vec_map:
            scalar = self.scratch_const(val)
            vec = self.alloc_scratch(name, length=8)
            self.add("valu", ("vbroadcast", vec, scalar))
            self.const_vec_map[val] = vec
        return self.const_vec_map[val]

    def build_hash_vector(self, val_vec_addr, tmp1_vec, tmp2_vec):
        """Build vectorized VALU slots for the 6-stage hash function."""
        slots = []
        for op1, val1, op2, op3, val3 in HASH_STAGES:
            c1 = self.scratch_const_vector(val1)
            c3 = self.scratch_const_vector(val3)
            slots.append(("valu", (op1, tmp1_vec, val_vec_addr, c1)))
            slots.append(("valu", (op3, tmp2_vec, val_vec_addr, c3)))
            slots.append(("valu", (op2, val_vec_addr, tmp1_vec, tmp2_vec)))
        return slots

    def build_kernel(self, forest_height, n_nodes, batch_size, rounds):
        """
        Build the tree-traversal kernel using VLEN=8 SIMD vectorization
        for full vector chunks and a scalar fallback for any tail elements.
        """
        tmp_addr = self.alloc_scratch("tmp_addr")
        tmp_addr2 = self.alloc_scratch("tmp_addr2")

        init_vars = [
            "rounds",
            "n_nodes",
            "batch_size",
            "forest_height",
            "forest_values_p",
            "inp_indices_p",
            "inp_values_p",
        ]
        for v in init_vars:
            self.alloc_scratch(v, 1)
        header_tmp = self.alloc_scratch("header_tmp")
        for i, v in enumerate(init_vars):
            self.add("load", ("const", header_tmp, i))
            self.add("load", ("load", self.scratch[v], header_tmp))

        idx_vec = self.alloc_scratch("idx_vec", length=8)
        val_vec = self.alloc_scratch("val_vec", length=8)
        node_addr_vec = self.alloc_scratch("node_addr_vec", length=8)
        node_val_vec = self.alloc_scratch("node_val_vec", length=8)
        hash_tmp1_vec = self.alloc_scratch("hash_tmp1_vec", length=8)
        hash_tmp2_vec = self.alloc_scratch("hash_tmp2_vec", length=8)
        mod_vec = self.alloc_scratch("mod_vec", length=8)
        add1_vec = self.alloc_scratch("add1_vec", length=8)
        mask_vec = self.alloc_scratch("mask_vec", length=8)

        one_vec = self.scratch_const_vector(1, name="one_vec")
        zero_vec = self.scratch_const_vector(0, name="zero_vec")

        n_nodes_vec = self.alloc_scratch("n_nodes_vec", length=8)
        self.add("valu", ("vbroadcast", n_nodes_vec, self.scratch["n_nodes"]))
        forest_base_vec = self.alloc_scratch("forest_base_vec", length=8)
        self.add("valu", ("vbroadcast", forest_base_vec, self.scratch["forest_values_p"]))

        body = []

        vec_step = 8
        vec_iters = batch_size // vec_step
        tail = batch_size % vec_step

        tmp_idx_tail = self.alloc_scratch("tmp_idx_tail")
        tmp_val_tail = self.alloc_scratch("tmp_val_tail")
        tmp_node_val_tail = self.alloc_scratch("tmp_node_val_tail")
        h_tmp1 = self.alloc_scratch("h_tmp1")
        h_tmp2 = self.alloc_scratch("h_tmp2")
        tmp_add_tail = self.alloc_scratch("tmp_add_tail")
        tmp_cond_tail = self.alloc_scratch("tmp_cond_tail")
        one_const = self.scratch_const(1)
        two_const = self.scratch_const(2)
        zero_const = self.scratch_const(0)

        for vi in range(vec_iters):
            i = vi * vec_step
            i_const = self.scratch_const(i)

            body.append(("alu", ("+", tmp_addr, self.scratch["inp_indices_p"], i_const)))
            body.append(("load", ("vload", idx_vec, tmp_addr)))

            body.append(("alu", ("+", tmp_addr2, self.scratch["inp_values_p"], i_const)))
            body.append(("load", ("vload", val_vec, tmp_addr2)))

            for _ in range(rounds):
                body.append(("valu", ("+", node_addr_vec, idx_vec, forest_base_vec)))
                for lane in range(8):
                    body.append(("load", ("load_offset", node_val_vec, node_addr_vec, lane)))

                body.append(("valu", ("^", val_vec, val_vec, node_val_vec)))
                body.extend(self.build_hash_vector(val_vec, hash_tmp1_vec, hash_tmp2_vec))

                body.append(("valu", ("&", mod_vec, val_vec, one_vec)))
                body.append(("valu", ("+", add1_vec, mod_vec, one_vec)))

                body.append(("valu", ("<<", idx_vec, idx_vec, one_vec)))
                body.append(("valu", ("+", idx_vec, idx_vec, add1_vec)))

                body.append(("valu", ("<", mask_vec, idx_vec, n_nodes_vec)))
                body.append(("flow", ("vselect", idx_vec, mask_vec, idx_vec, zero_vec)))

            body.append(("alu", ("+", tmp_addr, self.scratch["inp_indices_p"], i_const)))
            body.append(("store", ("vstore", tmp_addr, idx_vec)))

            body.append(("alu", ("+", tmp_addr2, self.scratch["inp_values_p"], i_const)))
            body.append(("store", ("vstore", tmp_addr2, val_vec)))

        if tail:
            start = vec_iters * vec_step
            for i in range(start, start + tail):
                i_const = self.scratch_const(i)
                body.append(("alu", ("+", tmp_addr, self.scratch["inp_indices_p"], i_const)))
                body.append(("load", ("load", tmp_idx_tail, tmp_addr)))

                body.append(("alu", ("+", tmp_addr2, self.scratch["inp_values_p"], i_const)))
                body.append(("load", ("load", tmp_val_tail, tmp_addr2)))

                for r in range(rounds):
                    body.append(
                        ("alu", ("+", tmp_addr, self.scratch["forest_values_p"], tmp_idx_tail))
                    )
                    body.append(("load", ("load", tmp_node_val_tail, tmp_addr)))

                    body.append(("alu", ("^", tmp_val_tail, tmp_val_tail, tmp_node_val_tail)))
                    body.extend(self.build_hash(tmp_val_tail, h_tmp1, h_tmp2, r, i))

                    body.append(("alu", ("&", tmp_add_tail, tmp_val_tail, one_const)))
                    body.append(("alu", ("+", tmp_add_tail, tmp_add_tail, one_const)))
                    body.append(("alu", ("*", tmp_idx_tail, tmp_idx_tail, two_const)))
                    body.append(("alu", ("+", tmp_idx_tail, tmp_idx_tail, tmp_add_tail)))

                    body.append(
                        ("alu", ("<", tmp_cond_tail, tmp_idx_tail, self.scratch["n_nodes"]))
                    )
                    body.append(
                        ("flow", ("select", tmp_idx_tail, tmp_cond_tail, tmp_idx_tail, zero_const))
                    )

                body.append(("alu", ("+", tmp_addr, self.scratch["inp_indices_p"], i_const)))
                body.append(("store", ("store", tmp_addr, tmp_idx_tail)))

                body.append(("alu", ("+", tmp_addr2, self.scratch["inp_values_p"], i_const)))
                body.append(("store", ("store", tmp_addr2, tmp_val_tail)))

        all_slots = self.pending_slots + body
        self.instrs.extend(self.build(all_slots))
        self.pending_slots = []
        self.instrs.append({"flow": [("pause",)]})
