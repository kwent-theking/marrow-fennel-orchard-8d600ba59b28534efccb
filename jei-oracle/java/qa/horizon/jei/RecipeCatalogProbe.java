package qa.horizon.jei;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import java.io.BufferedWriter;
import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.lang.management.MemoryType;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.concurrent.TimeUnit;
import java.util.function.Function;
import mezz.jei.api.constants.VanillaTypes;
import mezz.jei.api.gui.IRecipeLayoutDrawable;
import mezz.jei.api.gui.ingredient.IRecipeSlotDrawable;
import mezz.jei.api.ingredients.subtypes.UidContext;
import mezz.jei.api.recipe.IFocus;
import mezz.jei.api.recipe.IRecipeManager;
import mezz.jei.api.recipe.RecipeIngredientRole;
import mezz.jei.api.recipe.RecipeType;
import mezz.jei.api.recipe.category.IRecipeCategory;
import mezz.jei.api.runtime.IJeiRuntime;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.item.ItemStack;

/** Exports only data exposed by the installed JEI runtime, on its client thread. */
final class RecipeCatalogProbe {
    private static final Gson JSON = new Gson();
    private static final HexFormat HEX = HexFormat.of();
    private static final Set<String> SAMPLES = Set.of(
        "minecraft:iron_ingot", "minecraft:raw_iron", "minecraft:oak_planks", "create:precision_mechanism");
    private static final Set<RecipeIngredientRole> LOOKUP_ROLES = Set.of(
        RecipeIngredientRole.INPUT, RecipeIngredientRole.CATALYST, RecipeIngredientRole.OUTPUT);
    /** JEI's recipe focus ("R") and its use focus ("U"), which also lists the categories the stack is a catalyst of. */
    private static final List<RecipeIngredientRole> OUTPUT_ROLES = List.of(RecipeIngredientRole.OUTPUT);
    private static final List<RecipeIngredientRole> USE_ROLES =
        List.of(RecipeIngredientRole.INPUT, RecipeIngredientRole.CATALYST);
    /** Categories Horizon draws its own way from the interactive captures (jei::CRAFTING, ASSEMBLY, LASER). */
    private static final Set<String> DEDICATED = Set.of(
        "minecraft:crafting", "create:sequenced_assembly", "industrialforegoing:laser_ore");
    /** Where each layout is placed for its draw capture: the exported bounds' origin. */
    private static final int ORIGIN_X = 160;
    private static final int ORIGIN_Y = 95;
    /** Caps for the unique draw table, including its JSON array framing in the byte cap. */
    private static final int OPS_BUDGET = 600_000;
    private static final long DRAW_BYTES_BUDGET = 48L * 1024 * 1024;
    private static final int EVIDENCE_PER_CATEGORY = 3;
    /** Keys whose live lookups run between two budget checks. */
    private static final int LIVE_BATCH = 512;
    /** Live lookups stop once the heap in use passes this share of the maximum heap. */
    private static final double LIVE_HEAP_LIMIT = 0.80;
    /** Free heap kept after a full collection. Minecraft, JEI and the 128 mods alone hold ~88% of the
     *  stand client's 5200 MiB, so a fixed reserve, not a ratio, decides when lookups must stop. */
    private static final long LIVE_HEAP_RESERVE = 512L * 1024 * 1024;
    /** The longest the live lookups may run, whatever deadline the driver sets. */
    private static final long LIVE_MAX_SECONDS = 1200;
    /** Their time when recipe-catalog.go names no deadline. */
    private static final long LIVE_DEFAULT_SECONDS = 900;
    /** JSON characters of recipes and ingredient sets first seen at lookup time; past this the remaining keys keep the static index. */
    private static final long LOOKUP_TIME_BUDGET = 8L * 1024 * 1024;
    /** Keys of each kind (lookup_time, variant, plain) whose lookups are repeated and described for the stand check. */
    private static final int EVIDENCE_KEYS = 32;
    /** An evidence key has at most this many recipes and uses, each described. */
    private static final int EVIDENCE_RECIPES = 64;
    /** Plain and variant keys are evidence candidates when their hash is a multiple of these; lookup-time keys always are. */
    private static final int PLAIN_STRIDE = 397;
    private static final int VARIANT_STRIDE = 23;

    private final IJeiRuntime runtime;
    private final IRecipeManager manager;
    private final MessageDigest sha256 = newSha256();
    private final Map<RecipeType<?>, Map<Object, Integer>> indices = new HashMap<>();
    /** The dedupe maps hold a digest of each key's JSON, not the key: the objects would stay in the heap the live lookups need. */
    private final Map<String, Integer> previews = new HashMap<>();
    /** Each exported recipe by what it holds without its draw, to find plugins' fresh copies before capturing them. */
    private final Map<String, Integer> bySignature = new HashMap<>();
    private final Map<String, Integer> alternativeSets = new HashMap<>();
    private final Map<String, Integer> missingLayouts = new HashMap<>();
    /** Built while the categories export, then packed into the int[] maps below and released before the live lookups. */
    private Map<Object, Set<Integer>> recipesByItem = new HashMap<>();
    private Map<Object, Set<Integer>> usesByItem = new HashMap<>();
    /** The static index keys use once live lookups stop: sorted recipe indices per focus key. */
    private Map<Object, int[]> staticRecipes = Map.of();
    private Map<Object, int[]> staticUses = Map.of();
    private int recipeCount;
    private int overlappingSlots;
    private final Map<String, Integer> drawCaptured = new TreeMap<>();
    private final Map<String, Map<String, Integer>> drawFallback = new TreeMap<>();
    private final Map<String, String> drawHints = new TreeMap<>();
    private final Map<String, Integer> evidenceWritten = new HashMap<>();
    /** Digest of each unique draw list's JSON (the lists are in the table file) to its index. */
    private final Map<String, Integer> drawIndices = new HashMap<>();
    private final Map<String, CategoryDrawBudget> categoryDrawBudgets = new TreeMap<>();
    private int drawOps;
    private int recoveredDrawRecipes;
    private final Map<String, Integer> recoveredDrawCategories = new TreeMap<>();
    private final Map<String, Integer> extendedDrawCategories = new TreeMap<>();
    private long drawBytes = 2; // Array brackets.
    private int categoryOpsLimit;
    private long categoryBytesLimit;
    private int capturedRecipes;
    private int previewRecipes;
    private BufferedWriter drawTable;
    private BufferedWriter drawEvidence;
    /** Recipes no registered category listing returned: plugins made them during a focused lookup. */
    private final Set<Integer> lookupTimeIndices = new HashSet<>();
    private final Map<String, Integer> lookupTimeCategories = new TreeMap<>();
    private final Map<String, Integer> lookupTimeClasses = new TreeMap<>();
    private final Map<String, Integer> evidenceKeys = new TreeMap<>();
    private long lookupTimeChars;
    private long heapPeak;
    private int fullCollections;
    private String heapMeasure = "runtime";
    /** Heap in use after a full collection at each phase boundary, to show where memory went. */
    private long heapBaseline;
    private long heapAfterExport;
    private long heapAfterLive;

    private record SlotPosition(String role, List<Integer> rect) {}

    private record Deadline(long nanos, String source) {}

    private static final class CategoryDrawBudget {
        int lists;
        int ops;
        long bytes;
        int maxCandidateOps;
        long maxCandidateBytes;

        Map<String, Object> summary(int opsLimit, long bytesLimit) {
            long guaranteedRecipes = Math.min(opsLimit / maxCandidateOps, bytesLimit / maxCandidateBytes);
            return Map.of("unique_lists", lists, "unique_ops", ops, "unique_bytes", bytes,
                "max_candidate_ops", maxCandidateOps, "max_candidate_bytes", maxCandidateBytes,
                "guaranteed_recipes", guaranteedRecipes);
        }
    }

    private RecipeCatalogProbe(IJeiRuntime runtime) {
        this.runtime = runtime;
        this.manager = runtime.getRecipeManager();
    }

    static Map<String, Object> export(IJeiRuntime runtime, List<ItemStack> items,
                                     Function<ItemStack, String> itemKey, Path directory) throws IOException {
        return new RecipeCatalogProbe(runtime).export(items, itemKey, directory);
    }

    private Map<String, Object> export(List<ItemStack> items, Function<ItemStack, String> itemKey,
                                       Path directory) throws IOException {
        var samples = new ArrayList<Map<String, Object>>();
        int matches = 0;
        int processed = 0;
        int liveKeys = 0;
        int lookupTimeKeys = 0;
        int batches = 0;
        long liveNanos = 0;
        String stop = "complete";
        String deadlineSource = "none";
        var categories = manager.createRecipeCategoryLookup().get().toList();
        // Reserve one share for categories that only surface in a focused lookup.
        long shares = 1 + categories.stream()
            .filter(category -> !DEDICATED.contains(category.getRecipeType().getUid().toString())).count();
        categoryOpsLimit = (int) (OPS_BUDGET / shares);
        categoryBytesLimit = (DRAW_BYTES_BUDGET - 2) / shares;
        try (var recipes = Files.newBufferedWriter(directory.resolve("recipe-data.jsonl"));
             var focus = Files.newBufferedWriter(directory.resolve("recipe-focus.jsonl"));
             var alternatives = Files.newBufferedWriter(directory.resolve("recipe-alternatives.jsonl"));
             var table = Files.newBufferedWriter(directory.resolve("recipe-draw-table.json"));
             var evidence = Files.newBufferedWriter(directory.resolve("recipe-draw-evidence.jsonl"));
             var liveEvidence = Files.newBufferedWriter(directory.resolve("recipe-live-evidence.jsonl"))) {
            drawEvidence = evidence;
            drawTable = table;
            table.write('[');
            heapBaseline = fullCollectionHeap();
            for (var category : categories) {
                exportCategory(category, recipes, alternatives);
            }
            progress(directory, processed, items.size(), liveKeys);
            // Everything the export built is on disk: keep only the packed static index, then measure what is left.
            staticRecipes = compact(recipesByItem);
            staticUses = compact(usesByItem);
            recipesByItem = new HashMap<>();
            usesByItem = new HashMap<>();
            heapAfterExport = fullCollectionHeap();
            long liveStart = System.nanoTime();
            var deadline = liveDeadline(directory, liveStart);
            deadlineSource = deadline.source();
            String reason = liveStop(deadline.nanos(), 0);
            boolean live = reason == null;
            if (!live) stop = reason;
            for (int start = 0; start < items.size(); start += LIVE_BATCH) {
                long batchStart = System.nanoTime();
                for (var item : items.subList(start, Math.min(items.size(), start + LIVE_BATCH))) {
                    var key = itemKey.apply(item);
                    var id = BuiltInRegistries.ITEM.getKey(item.getItem()).toString();
                    boolean sample = SAMPLES.contains(id) && item.getComponentsPatch().isEmpty();
                    List<Integer> outputs;
                    List<Integer> uses;
                    if (live || sample) {
                        // The live focused API, including recipes plugins supply at lookup time.
                        outputs = focused(item, OUTPUT_ROLES, recipes, alternatives);
                        uses = focused(item, USE_ROLES, recipes, alternatives);
                        liveKeys++;
                        boolean lookupTime = outputs.stream().anyMatch(lookupTimeIndices::contains)
                            || uses.stream().anyMatch(lookupTimeIndices::contains);
                        if (lookupTime) lookupTimeKeys++;
                        if (!sample) recordEvidence(item, key, id, lookupTime, outputs, uses, liveEvidence);
                    } else {
                        var uid = focusKey(item);
                        outputs = indexList(staticRecipes, uid);
                        uses = indexList(staticUses, uid);
                    }
                    var row = Map.<String, Object>of("key", key, "recipes", outputs, "uses", uses);
                    if (!outputs.isEmpty() || !uses.isEmpty()) {
                        line(focus, row);
                        matches++;
                    }
                    if (sample) samples.add(row);
                    processed++;
                }
                batches++;
                recipes.flush();
                alternatives.flush();
                focus.flush();
                liveEvidence.flush();
                progress(directory, processed, items.size(), liveKeys);
                if (live && (reason = liveStop(deadline.nanos(), System.nanoTime() - batchStart)) != null) {
                    live = false;
                    stop = reason;
                    liveNanos = System.nanoTime() - liveStart;
                }
            }
            if (live) liveNanos = System.nanoTime() - liveStart;
            table.write(']');
        }
        heapAfterLive = fullCollectionHeap();
        Files.writeString(directory.resolve("recipe-lookups.json"), JSON.toJson(samples));
        var summary = new LinkedHashMap<String, Object>();
        summary.put("items", items.size());
        summary.put("recipes", recipeCount);
        summary.put("indexed_items", matches);
        summary.put("alternative_sets", alternativeSets.size());
        summary.put("missing_layouts", missingLayouts);
        summary.put("overlapping_slots", overlappingSlots);
        summary.put("captured_recipes", capturedRecipes);
        summary.put("slot_preview_recipes", previewRecipes);
        summary.put("draw_ops", drawOps);
        summary.put("slot_preview_to_draw_jei_2f", recoveredDrawRecipes);
        summary.put("slot_preview_to_draw_jei_2f_by_category", recoveredDrawCategories);
        summary.put("scissor_gradient_draw_jei_2f_by_category", extendedDrawCategories);
        summary.put("draw_bytes", drawBytes);
        summary.put("draw_unique_lists", drawIndices.size());
        summary.put("draw_references", capturedRecipes);
        var perCategory = new TreeMap<String, Map<String, Object>>();
        categoryDrawBudgets.forEach((category, usage) ->
            perCategory.put(category, usage.summary(categoryOpsLimit, categoryBytesLimit)));
        summary.put("draw_budget", Map.of("ops_limit", OPS_BUDGET, "bytes_limit", DRAW_BYTES_BUDGET,
            "category_ops_limit", categoryOpsLimit, "category_bytes_limit", categoryBytesLimit,
            "categories", perCategory));
        summary.put("draw_captured", drawCaptured);
        summary.put("draw_fallback", drawFallback);
        summary.put("draw_hints", drawHints);
        var live = new LinkedHashMap<String, Object>();
        live.put("live_keys", liveKeys);
        live.put("static_keys", items.size() - liveKeys);
        live.put("live_seconds", Math.round(liveNanos / 1e8) / 10.0);
        live.put("stop", stop);
        live.put("deadline", deadlineSource);
        live.put("batches", batches);
        live.put("heap_peak_mb", heapPeak >> 20);
        live.put("heap_max_mb", Runtime.getRuntime().maxMemory() >> 20);
        live.put("heap_limit_mb", liveHeapLimit() >> 20);
        live.put("heap_measure", heapMeasure);
        live.put("full_collections", fullCollections);
        live.put("heap_baseline_mb", heapBaseline >> 20);
        live.put("heap_after_export_mb", heapAfterExport >> 20);
        live.put("heap_before_live_mb", heapAfterExport >> 20);
        live.put("heap_after_live_mb", heapAfterLive >> 20);
        live.put("retained", Map.of("previews", previews.size(), "by_signature", bySignature.size(),
            "alternative_sets", alternativeSets.size(), "draw_lists", drawIndices.size(),
            "indexed_recipe_objects", indices.values().stream().mapToInt(Map::size).sum(),
            "static_recipe_keys", staticRecipes.size(), "static_use_keys", staticUses.size()));
        live.put("lookup_time_recipes", lookupTimeIndices.size());
        live.put("lookup_time_keys", lookupTimeKeys);
        live.put("lookup_time_chars", lookupTimeChars);
        live.put("lookup_time_categories", lookupTimeCategories);
        live.put("lookup_time_classes", lookupTimeClasses);
        live.put("evidence_keys", evidenceKeys);
        summary.put("live_lookup", live);
        var bytes = new LinkedHashMap<String, Long>();
        for (var name : List.of("recipe-data.jsonl", "recipe-alternatives.jsonl", "recipe-focus.jsonl",
                "recipe-draw-table.json")) {
            bytes.put(name, Files.size(directory.resolve(name)));
        }
        summary.put("file_bytes", bytes);
        summary.put("catalog_source_bytes", bytes.values().stream().mapToLong(Long::longValue).sum());
        return summary;
    }

    private <T> void exportCategory(IRecipeCategory<T> category, BufferedWriter output,
                                    BufferedWriter alternatives) throws IOException {
        var recipes = manager.createRecipeLookup(category.getRecipeType()).get().iterator();
        var categoryRecipes = new LinkedHashSet<Integer>();
        while (recipes.hasNext()) {
            T recipe = recipes.next();
            int index = exportRecipe(category, recipe, output, alternatives, true);
            if (index < 0) continue;
            categoryRecipes.add(index);
            var supplier = manager.getRecipeIngredients(category, recipe, LOOKUP_ROLES);
            for (var role : LOOKUP_ROLES) {
                var target = role == RecipeIngredientRole.OUTPUT ? recipesByItem : usesByItem;
                for (var ingredient : supplier.getIngredients(role)) {
                    if (ingredient.getType() == VanillaTypes.ITEM_STACK
                            && ingredient.getIngredient() instanceof ItemStack item) {
                        target.computeIfAbsent(focusKey(item), ignored -> new LinkedHashSet<>()).add(index);
                    }
                }
            }
        }
        manager.createRecipeCatalystLookup(category.getRecipeType()).getItemStack().forEach(item ->
            usesByItem.computeIfAbsent(focusKey(item), ignored -> new LinkedHashSet<>()).addAll(categoryRecipes));
    }

    private static Map<Object, int[]> compact(Map<Object, Set<Integer>> source) {
        var packed = new HashMap<Object, int[]>();
        source.forEach((key, indexSet) ->
            packed.put(key, indexSet.stream().mapToInt(Integer::intValue).sorted().toArray()));
        return packed;
    }

    private static List<Integer> indexList(Map<Object, int[]> index, Object key) {
        return Arrays.stream(index.getOrDefault(key, new int[0])).boxed().toList();
    }

    private Object focusKey(ItemStack item) {
        return runtime.getIngredientManager().getIngredientHelper(VanillaTypes.ITEM_STACK)
            .getUid(item, UidContext.Recipe);
    }

    private List<? extends IFocus<?>> focuses(ItemStack item, List<RecipeIngredientRole> roles) {
        var factory = runtime.getJeiHelpers().getFocusFactory();
        return roles.stream().map(role -> factory.createFocus(role, VanillaTypes.ITEM_STACK, item)).toList();
    }

    private List<Integer> focused(ItemStack item, List<RecipeIngredientRole> roles,
                                  BufferedWriter recipes, BufferedWriter alternatives) throws IOException {
        var focuses = focuses(item, roles);
        var found = new ArrayList<Integer>();
        for (var category : manager.createRecipeCategoryLookup().limitFocus(focuses).get().toList()) {
            appendFocused(category, focuses, recipes, alternatives, found);
        }
        return found;
    }

    private <T> void appendFocused(IRecipeCategory<T> category, List<? extends IFocus<?>> focuses,
                                   BufferedWriter recipes, BufferedWriter alternatives,
                                   List<Integer> found) throws IOException {
        var iterator = manager.createRecipeLookup(category.getRecipeType()).limitFocus(focuses).get().iterator();
        while (iterator.hasNext()) {
            int index = exportRecipe(category, iterator.next(), recipes, alternatives, false);
            if (index >= 0) found.add(index);
        }
    }

    /**
     * Repeats an evidence candidate's two lookups and writes what each listed recipe
     * holds, apart from the export's indices, for the stand's comparison with Rust.
     */
    private void recordEvidence(ItemStack item, String key, String id, boolean lookupTime,
                                List<Integer> outputs, List<Integer> uses, BufferedWriter output) throws IOException {
        if ((outputs.isEmpty() && uses.isEmpty())
                || outputs.size() > EVIDENCE_RECIPES || uses.size() > EVIDENCE_RECIPES) return;
        String kind = lookupTime ? "lookup_time" : key.equals(id) ? "plain" : "variant";
        int stride = switch (kind) {
            case "plain" -> PLAIN_STRIDE;
            case "variant" -> VARIANT_STRIDE;
            default -> 1;
        };
        if (Math.floorMod(key.hashCode(), stride) != 0 || evidenceKeys.getOrDefault(kind, 0) >= EVIDENCE_KEYS) return;
        evidenceKeys.merge(kind, 1, Integer::sum);
        line(output, Map.of("key", key, "id", id, "kind", kind,
            "recipes", described(item, OUTPUT_ROLES), "uses", described(item, USE_ROLES)));
    }

    private Map<String, Object> described(ItemStack item, List<RecipeIngredientRole> roles) {
        var focuses = focuses(item, roles);
        var described = new ArrayList<Map<String, Object>>();
        for (var category : manager.createRecipeCategoryLookup().limitFocus(focuses).get().toList()) {
            describeFocused(category, focuses, described);
        }
        return Map.of("n", described.size(), "recipes", described);
    }

    private <T> void describeFocused(IRecipeCategory<T> category, List<? extends IFocus<?>> focuses,
                                     List<Map<String, Object>> described) {
        var iterator = manager.createRecipeLookup(category.getRecipeType()).limitFocus(focuses).get().iterator();
        while (iterator.hasNext()) {
            var descriptor = descriptor(category, iterator.next());
            if (descriptor != null) described.add(descriptor);
        }
    }

    /** A recipe as the stand compares it: category, source ids and each role's ingredients as sorted id*amount. */
    private <T> Map<String, Object> descriptor(IRecipeCategory<T> category, T recipe) {
        var layout = manager.createRecipeLayoutDrawable(
            category, recipe, runtime.getJeiHelpers().getFocusFactory().getEmptyFocusGroup()).orElse(null);
        if (layout == null) return null;
        return describeLayout(layout);
    }

    static Map<String, Object> describeLayout(IRecipeLayoutDrawable<?> layout) {
        var roles = new TreeMap<String, List<String>>();
        for (var slot : layout.getRecipeSlotsView().getSlotViews()) {
            if (!(slot instanceof IRecipeSlotDrawable)) continue;
            var values = roles.computeIfAbsent(slot.getRole().name(), ignored -> new ArrayList<>());
            slot.getAllIngredients().map(JeiProbe::ingredient)
                .forEachOrdered(fields -> values.add(fields.get("id") + "*" + fields.get("amount")));
        }
        roles.values().forEach(Collections::sort);
        return Map.of("category", layout.getRecipeCategory().getRecipeType().getUid().toString(),
            "source_ids", layout.getSourceRecipeIds().stream().map(Object::toString).toList(), "roles", roles);
    }

    private <T> int exportRecipe(IRecipeCategory<T> category, T recipe, BufferedWriter output,
                                 BufferedWriter alternatives, boolean registered) throws IOException {
        var type = category.getRecipeType();
        var categoryId = type.getUid().toString();
        var seen = indices.computeIfAbsent(type, ignored -> new IdentityHashMap<>());
        var known = seen.get(recipe);
        if (known != null) return known;
        var layout = manager.createRecipeLayoutDrawable(
            category, recipe, runtime.getJeiHelpers().getFocusFactory().getEmptyFocusGroup()).orElse(null);
        if (layout == null) {
            if (registered) seen.put(recipe, -1);
            missingLayouts.merge(categoryId, 1, Integer::sum);
            return -1;
        }
        var bounds = layout.getRect();
        var positioned = new LinkedHashMap<SlotPosition, List<Map<String, Object>>>();
        boolean transferInputsMerged = false;
        var rawInputs = new ArrayList<List<Map<String, Object>>>();
        for (var slot : layout.getRecipeSlotsView().getSlotViews()) {
            boolean input = slot.getRole() == RecipeIngredientRole.INPUT;
            if (input || slot instanceof IRecipeSlotDrawable) {
                var values = slot.getAllIngredients().map(JeiProbe::ingredient).toList();
                if (input) rawInputs.add(values);
                if (!(slot instanceof IRecipeSlotDrawable drawable)) {
                    transferInputsMerged = true;
                    continue;
                }
                var rect = drawable.getRect();
                var position = new SlotPosition(slot.getRole().name(),
                    List.of(rect.getX(), rect.getY(), rect.getWidth(), rect.getHeight()));
                var atPosition = positioned.get(position);
                if (atPosition == null) {
                    positioned.put(position, new ArrayList<>(values));
                } else {
                    atPosition.addAll(values);
                    overlappingSlots++;
                    transferInputsMerged |= input;
                }
            }
        }
        var slots = new ArrayList<Map<String, Object>>(positioned.size());
        for (var entry : positioned.entrySet()) {
            var position = entry.getKey();
            slots.add(Map.of("role", position.role(), "rect", position.rect(),
                "ingredient_set", alternativeSet(entry.getValue(), alternatives, !registered)));
        }
        var title = category.getTitle().getString();
        var sourceIds = layout.getSourceRecipeIds().stream().map(Object::toString).toList();
        var transferInputs = new ArrayList<Integer>();
        if (transferInputsMerged) {
            for (var input : rawInputs) transferInputs.add(alternativeSet(input, alternatives, !registered));
        }
        var signature = List.<Object>of(title, categoryId, bounds.getWidth(), bounds.getHeight(), sourceIds,
            slots, transferInputs);
        // Plugins may build a new object for the same recipe on every lookup: keep its first index, uncaptured again.
        String signatureDigest = null;
        if (!registered) {
            signatureDigest = digest(signature);
            var same = bySignature.get(signatureDigest);
            if (same != null) return same;
        }
        var capture = DEDICATED.contains(categoryId) ? DrawCapture.Result.skipped("dedicated")
            : capture(categoryId, layout);
        int drawRef = capture.captured() ? internDraw(categoryId, capture.ops(), !registered) : -1;
        if (capture.captured() && drawRef < 0) capture = DrawCapture.Result.skipped("budget");
        var page = new LinkedHashMap<String, Object>(Map.of(
            "category", categoryId, "bounds", List.of(ORIGIN_X, ORIGIN_Y, bounds.getWidth(), bounds.getHeight()),
            "source_ids", sourceIds, "slots", slots,
            "transfer_button", List.of(0, 0, 0, 0), "slot_preview", !capture.captured()));
        if (drawRef >= 0) page.put("draw_ref", drawRef);
        else page.put("draw", List.of());
        if (transferInputsMerged) page.put("transfer_input_sets", transferInputs);
        var preview = Map.<String, Object>of("title", title, "pages", List.of(page));
        var previewJson = JSON.toJson(preview);
        var previewDigest = digestText(previewJson);
        Integer index = previews.get(previewDigest);
        if (index == null) {
            index = recipeCount++;
            previews.put(previewDigest, index);
            int written = writeLine(output, previewJson);
            count(categoryId, index, capture);
            if (!registered) {
                lookupTimeIndices.add(index);
                lookupTimeChars += written;
                lookupTimeCategories.merge(categoryId, 1, Integer::sum);
                lookupTimeClasses.merge(recipe.getClass().getName(), 1, Integer::sum);
            }
        }
        bySignature.putIfAbsent(signatureDigest != null ? signatureDigest : digest(signature), index);
        if (registered) seen.put(recipe, index);
        return index;
    }

    /** The layout's GuiGraphics calls, moved to the bounds' origin, recorded by DrawCapture instead of drawn. */
    private DrawCapture.Result capture(String categoryId, IRecipeLayoutDrawable<?> layout) {
        var mc = Minecraft.getInstance();
        var graphics = new GuiGraphics(mc, mc.renderBuffers().bufferSource());
        var rect = layout.getRect();
        graphics.pose().translate(ORIGIN_X - rect.getX(), ORIGIN_Y - rect.getY(), 0);
        DrawCapture.Result result;
        DrawCapture.begin(ORIGIN_X, ORIGIN_Y);
        SceneCapture.begin(categoryId, cyclingFirstSlot(layout));
        try {
            layout.drawRecipe(graphics, -1000, -1000);
        } catch (RuntimeException e) {
            DrawCapture.uncaptured("exception:" + e.getClass().getSimpleName());
        } finally {
            SceneCapture.end();
            result = DrawCapture.end();
        }
        // Draw whatever was batched outside a captured call now, not in the next frame.
        graphics.flush();
        return result.captured() || result.reason() != null ? result : DrawCapture.Result.skipped("empty");
    }

    /** Whether JEI cycles the first slot through several ingredients, so what the layout draws from it changes. */
    private static boolean cyclingFirstSlot(IRecipeLayoutDrawable<?> layout) {
        var slots = layout.getRecipeSlotsView().getSlotViews();
        return !slots.isEmpty() && slots.get(0).getAllIngredients().limit(2).count() > 1;
    }

    /** Look up the complete ordered capture before charging the category that introduces it. */
    private int internDraw(String category, List<Map<String, Object>> ops, boolean lookupTime) throws IOException {
        String json = JSON.toJson(ops);
        byte[] utf8 = json.getBytes(StandardCharsets.UTF_8);
        String key = digestBytes(utf8);
        var known = drawIndices.get(key);
        if (known != null) return known;
        var usage = categoryDrawBudgets.computeIfAbsent(category, ignored -> new CategoryDrawBudget());
        int opCount = ops.size();
        long bytes = utf8.length + 1L; // Reserve a comma per list.
        usage.maxCandidateOps = Math.max(usage.maxCandidateOps, opCount);
        usage.maxCandidateBytes = Math.max(usage.maxCandidateBytes, bytes);
        int index = drawIndices.size();
        long tableBytes = bytes - (index == 0 ? 1 : 0);
        if (usage.ops + opCount > categoryOpsLimit || usage.bytes + bytes > categoryBytesLimit
                || drawOps + opCount > OPS_BUDGET || drawBytes + tableBytes > DRAW_BYTES_BUDGET) {
            return -1;
        }
        if (index != 0) drawTable.write(',');
        drawTable.write(json);
        drawIndices.put(key, index);
        usage.lists++;
        usage.ops += opCount;
        usage.bytes += bytes;
        drawOps += opCount;
        drawBytes += tableBytes;
        if (lookupTime) lookupTimeChars += json.length() + 1L;
        return index;
    }

    private void count(String categoryId, int index, DrawCapture.Result capture) throws IOException {
        if (capture.captured()) {
            capturedRecipes++;
            // The old gradient reached BufferSourceMixin and discarded the entire capture.
            if (capture.recoveredGradient()) {
                recoveredDrawRecipes++;
                recoveredDrawCategories.merge(categoryId, 1, Integer::sum);
            }
            if (capture.recoveredGradient() || capture.ops().stream().anyMatch(op -> "scissor_push".equals(op.get("op")))) {
                extendedDrawCategories.merge(categoryId, 1, Integer::sum);
            }
            drawCaptured.merge(categoryId, 1, Integer::sum);
            if (evidenceWritten.merge(categoryId, 1, Integer::sum) <= EVIDENCE_PER_CATEGORY) {
                line(drawEvidence, Map.of("index", index, "category", categoryId,
                    "origin", List.of(ORIGIN_X, ORIGIN_Y), "ops", capture.evidence()));
            }
        } else {
            previewRecipes++;
            drawFallback.computeIfAbsent(categoryId, ignored -> new TreeMap<>())
                .merge(capture.reason(), 1, Integer::sum);
            if (capture.hint() != null && !capture.hint().isEmpty()) drawHints.putIfAbsent(categoryId, capture.hint());
        }
    }

    private int alternativeSet(List<Map<String, Object>> ingredients, BufferedWriter output,
                               boolean lookupTime) throws IOException {
        var json = JSON.toJson(ingredients);
        var key = digestText(json);
        var index = alternativeSets.get(key);
        if (index != null) return index;
        int next = alternativeSets.size();
        alternativeSets.put(key, next);
        int written = writeLine(output, json);
        if (lookupTime) lookupTimeChars += written;
        return next;
    }

    private static MessageDigest newSha256() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /** The first 128 bits of the SHA-256 of a value's JSON, as the dedupe key. */
    private String digest(Object value) {
        return digestText(JSON.toJson(value));
    }

    private String digestText(String text) {
        return digestBytes(text.getBytes(StandardCharsets.UTF_8));
    }

    private String digestBytes(byte[] utf8) {
        sha256.reset();
        var hash = sha256.digest(utf8);
        return HEX.formatHex(hash, 0, 16);
    }

    /** When the live lookups stop: the driver's deadline in recipe-catalog.go, at most LIVE_MAX_SECONDS from now. */
    private static Deadline liveDeadline(Path directory, long now) {
        long cap = now + TimeUnit.SECONDS.toNanos(LIVE_MAX_SECONDS);
        long fallback = Math.min(cap, now + TimeUnit.SECONDS.toNanos(LIVE_DEFAULT_SECONDS));
        try {
            var text = Files.readString(directory.resolve("recipe-catalog.go")).trim();
            if (text.isEmpty()) return new Deadline(fallback, "default");
            long left = JSON.fromJson(text, JsonObject.class).get("live_deadline_ms").getAsLong()
                - System.currentTimeMillis();
            return new Deadline(Math.min(cap, now + TimeUnit.MILLISECONDS.toNanos(Math.max(0, left))), "driver");
        } catch (IOException | RuntimeException e) {
            return new Deadline(fallback, "default:" + e.getClass().getSimpleName());
        }
    }

    /**
     * Why the live lookups stop after this batch, or null while time, catalog size and heap allow more.
     * Another batch as long as the last one must end by the deadline.
     */
    static long liveHeapLimit() {
        long max = Runtime.getRuntime().maxMemory();
        return Math.max((long) (LIVE_HEAP_LIMIT * max), max - LIVE_HEAP_RESERVE);
    }

    private String liveStop(long deadline, long lastBatchNanos) {
        if (System.nanoTime() + lastBatchNanos >= deadline) return "time";
        if (lookupTimeChars > LOOKUP_TIME_BUDGET) return "size";
        long limit = liveHeapLimit();
        long used = heapInUse();
        if (used > limit) {
            // G1 reports the old generation after a young collection with its garbage: only a full collection tells what is live.
            System.gc();
            fullCollections++;
            used = heapInUse();
        }
        heapPeak = Math.max(heapPeak, used);
        return used > limit ? "memory" : null;
    }

    /**
     * The heap still in use after the last collection, when the collector reports it; else all of it,
     * garbage included, which can only stop the live lookups early.
     */
    private long heapInUse() {
        long collected = 0;
        try {
            for (var pool : ManagementFactory.getMemoryPoolMXBeans()) {
                var usage = pool.getType() == MemoryType.HEAP ? pool.getCollectionUsage() : null;
                if (usage != null) collected += usage.getUsed();
            }
        } catch (LinkageError | RuntimeException e) {
            collected = 0;
            heapMeasure = "runtime:" + e.getClass().getSimpleName();
        }
        if (collected > 0) {
            heapMeasure = "after_collection";
            return collected;
        }
        if (!heapMeasure.startsWith("runtime")) heapMeasure = "runtime";
        var memory = Runtime.getRuntime();
        return memory.totalMemory() - memory.freeMemory();
    }

    /** Heap in use after a forced full collection: the phase boundaries' measure. */
    private long fullCollectionHeap() {
        System.gc();
        fullCollections++;
        long used = heapInUse();
        heapPeak = Math.max(heapPeak, used);
        return used;
    }

    private void progress(Path directory, int processed, int total, int liveKeys) throws IOException {
        Files.writeString(directory.resolve("recipe-catalog-progress.json"), JSON.toJson(Map.of(
            "items_checked", processed, "items_total", total, "live_keys", liveKeys,
            "lookup_time_recipes", lookupTimeIndices.size(),
            "recipes", recipeCount, "alternative_sets", alternativeSets.size())));
    }

    /** Writes one JSON line and returns its length in characters. */
    private static int line(BufferedWriter output, Object value) throws IOException {
        return writeLine(output, JSON.toJson(value));
    }

    private static int writeLine(BufferedWriter output, String text) throws IOException {
        output.write(text);
        output.newLine();
        return text.length() + 1;
    }
}
