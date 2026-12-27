/*
 * Fast AccurateRip offset scanner for ready2rip.
 * Reads little-endian uint32 stereo frames from a raw file and finds a
 * sample offset whose AR v1/v2 CRC matches one of the target checksums.
 *
 * Range scan (default):
 *   ar_offset_scan <raw_path> <n_samples> <track> <total>
 *                  <lo> <hi> <step> <target_hex> [target_hex ...]
 *
 * Explicit offsets, with an optional fine-tune window around each hit:
 *   ar_offset_scan --offsets 6,48,-12 [--fine 5]
 *                  <raw_path> <n_samples> <track> <total>
 *                  <target_hex> [target_hex ...]
 *
 * Prints one line per match: MATCH <offset> <v1_hex> <v2_hex>
 * or:     NONE
 * All matching offsets are printed; the scan does not stop at the first hit.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define SKIP_FRAMES (5 * 588)
#define MAX_OFFSETS 8192

static void compute(
	const uint32_t *samples,
	size_t n,
	unsigned track,
	unsigned total,
	int offset,
	uint32_t *v1,
	uint32_t *v2)
{
	/* AccurateRip v1/v2: multiplier starts at 1 for the first sample. */
	size_t check_from = 0;
	size_t check_to = n;
	uint32_t csum_hi = 0;
	uint32_t csum_lo = 0;
	size_t i;

	if (track == 1)
		check_from += SKIP_FRAMES;
	if (track == total)
		check_to -= SKIP_FRAMES;

	for (i = 0; i < n; i++) {
		size_t mul = i + 1;
		int64_t src;
		uint32_t word;
		uint64_t product;

		if (mul < check_from || mul > check_to)
			continue;
		src = (int64_t)i + (int64_t)offset;
		word = (src >= 0 && (size_t)src < n) ? samples[src] : 0;
		product = (uint64_t)word * (uint64_t)mul;
		csum_hi += (uint32_t)(product >> 32);
		csum_lo += (uint32_t)product;
	}
	*v1 = csum_lo;
	*v2 = csum_lo + csum_hi;
}

static int parse_offsets(const char *text, int *offsets, int max_offsets)
{
	int count = 0;
	const char *cursor = text;

	while (*cursor && count < max_offsets) {
		char *end = NULL;
		long value = strtol(cursor, &end, 10);
		if (end == cursor)
			break;
		offsets[count++] = (int)value;
		cursor = end;
		if (*cursor == ',')
			cursor++;
		else if (*cursor)
			break;
	}
	return count;
}

static int already_seen(const int *seen, int n_seen, int offset)
{
	int i;
	for (i = 0; i < n_seen; i++) {
		if (seen[i] == offset)
			return 1;
	}
	return 0;
}

static int matches_target(uint32_t v1, uint32_t v2, const uint32_t *targets, int n_targets)
{
	int t;
	for (t = 0; t < n_targets; t++) {
		if (targets[t] == v1 || targets[t] == v2)
			return 1;
	}
	return 0;
}

int main(int argc, char **argv)
{
	const char *path;
	size_t n_samples;
	unsigned track, total;
	int lo = 0, hi = 0, step = 1;
	int fine = 0;
	int explicit = 0;
	int offsets[MAX_OFFSETS];
	int n_offsets = 0;
	uint32_t *targets;
	int n_targets;
	FILE *fp;
	uint32_t *samples;
	size_t got;
	int argi = 1;
	int seen[MAX_OFFSETS];
	int n_seen = 0;
	int found = 0;
	int i;

	if (argc > 1 && strcmp(argv[1], "--offsets") == 0) {
		if (argc < 8) {
			fprintf(stderr,
				"usage: ar_offset_scan --offsets LIST [--fine N] raw n track total targets...\n");
			return 2;
		}
		explicit = 1;
		n_offsets = parse_offsets(argv[2], offsets, MAX_OFFSETS);
		argi = 3;
		if (argi < argc && strcmp(argv[argi], "--fine") == 0) {
			if (argi + 1 >= argc)
				return 2;
			fine = (int)strtol(argv[argi + 1], NULL, 10);
			if (fine < 0)
				fine = 0;
			argi += 2;
		}
	}

	if (explicit) {
		if (argc - argi < 5) {
			fprintf(stderr,
				"usage: ar_offset_scan --offsets LIST [--fine N] raw n track total targets...\n");
			return 2;
		}
	} else if (argc < 9) {
		fprintf(stderr, "usage: ar_offset_scan raw n track total lo hi step targets...\n");
		return 2;
	}

	path = argv[argi];
	n_samples = (size_t)strtoull(argv[argi + 1], NULL, 10);
	track = (unsigned)strtoul(argv[argi + 2], NULL, 10);
	total = (unsigned)strtoul(argv[argi + 3], NULL, 10);
	if (!explicit) {
		lo = (int)strtol(argv[argi + 4], NULL, 10);
		hi = (int)strtol(argv[argi + 5], NULL, 10);
		step = (int)strtol(argv[argi + 6], NULL, 10);
		if (step == 0)
			step = 1;
		argi += 7;
	} else {
		argi += 4;
	}

	n_targets = argc - argi;
	if (n_targets < 1) {
		fprintf(stderr, "ar_offset_scan: need at least one target checksum\n");
		return 2;
	}
	targets = calloc((size_t)n_targets, sizeof(uint32_t));
	if (!targets)
		return 1;
	for (i = 0; i < n_targets; i++)
		targets[i] = (uint32_t)strtoul(argv[argi + i], NULL, 16);

	fp = fopen(path, "rb");
	if (!fp) {
		perror(path);
		free(targets);
		return 1;
	}
	samples = malloc(n_samples * sizeof(uint32_t));
	if (!samples) {
		fclose(fp);
		free(targets);
		return 1;
	}
	got = fread(samples, sizeof(uint32_t), n_samples, fp);
	fclose(fp);
	if (got != n_samples) {
		fprintf(stderr, "short read: %zu / %zu\n", got, n_samples);
		free(samples);
		free(targets);
		return 1;
	}

	if (!explicit) {
		int off;
		for (off = lo; off <= hi; off += step) {
			uint32_t v1, v2;
			compute(samples, n_samples, track, total, off, &v1, &v2);
			if (matches_target(v1, v2, targets, n_targets)) {
				printf("MATCH %d %08x %08x\n", off, v1, v2);
				found = 1;
			}
		}
	} else {
		for (i = 0; i < n_offsets; i++) {
			int off = offsets[i];
			int delta;
			uint32_t v1, v2;
			compute(samples, n_samples, track, total, off, &v1, &v2);
			if (!matches_target(v1, v2, targets, n_targets))
				continue;
			if (!already_seen(seen, n_seen, off) && n_seen < MAX_OFFSETS) {
				printf("MATCH %d %08x %08x\n", off, v1, v2);
				seen[n_seen++] = off;
				found = 1;
			}
			for (delta = -fine; delta <= fine; delta++) {
				int fine_off = off + delta;
				uint32_t fv1, fv2;
				if (delta == 0)
					continue;
				compute(samples, n_samples, track, total, fine_off, &fv1, &fv2);
				if (!matches_target(fv1, fv2, targets, n_targets))
					continue;
				if (already_seen(seen, n_seen, fine_off) || n_seen >= MAX_OFFSETS)
					continue;
				printf("MATCH %d %08x %08x\n", fine_off, fv1, fv2);
				seen[n_seen++] = fine_off;
				found = 1;
			}
		}
	}

	if (!found)
		printf("NONE\n");
	free(samples);
	free(targets);
	return 0;
}
