package qa.horizon.jei;

import com.buuz135.industrial.plugin.jei.IndustrialRecipeTypes;
import com.buuz135.industrial.recipe.LaserDrillOreRecipe;
import com.google.gson.Gson;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import io.netty.buffer.Unpooled;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashMap;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.function.Predicate;
import mezz.jei.api.constants.RecipeTypes;
import mezz.jei.api.constants.VanillaTypes;
import mezz.jei.api.gui.IRecipeLayoutDrawable;
import mezz.jei.api.gui.ingredient.IRecipeSlotDrawable;
import mezz.jei.api.gui.inputs.IJeiInputHandler;
import mezz.jei.api.ingredients.ITypedIngredient;
import mezz.jei.api.ingredients.subtypes.UidContext;
import mezz.jei.api.recipe.RecipeIngredientRole;
import mezz.jei.api.recipe.RecipeType;
import mezz.jei.api.runtime.IJeiRuntime;
import mezz.jei.common.Internal;
import mezz.jei.gui.ingredients.ListElementInfo;
import mezz.jei.gui.overlay.IngredientListOverlay;
import mezz.jei.gui.overlay.bookmarks.BookmarkOverlay;
import mezz.jei.common.network.packets.PacketRecipeTransferCountedWithResult;
import mezz.jei.common.network.packets.PacketRecipeTransferResult;
import mezz.jei.common.network.packets.PacketRecipeTransferWithResult;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.gui.screens.ConnectScreen;
import net.minecraft.client.gui.screens.DisconnectedScreen;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.client.gui.screens.TitleScreen;
import net.minecraft.client.gui.screens.inventory.AbstractContainerScreen;
import net.minecraft.client.gui.screens.inventory.InventoryScreen;
import net.minecraft.client.multiplayer.ServerData;
import net.minecraft.client.multiplayer.resolver.ServerAddress;
import net.minecraft.client.renderer.texture.TextureAtlas;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.component.DataComponents;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.nbt.ListTag;
import net.minecraft.nbt.Tag;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.inventory.AbstractContainerMenu;
import net.minecraft.world.inventory.CraftingMenu;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.Vec3;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.fml.common.Mod;
import net.neoforged.fml.ModList;
import net.neoforged.neoforge.client.extensions.common.IClientFluidTypeExtensions;
import net.neoforged.neoforge.client.event.ClientTickEvent;
import net.neoforged.neoforge.client.event.RenderFrameEvent;
import net.neoforged.neoforge.common.NeoForge;
import net.neoforged.neoforge.fluids.FluidStack;

@Mod(value = "horizon_jei_probe", dist = Dist.CLIENT)
public final class JeiProbe {
    private static final Gson JSON = new Gson();
    private static final BlockPos TABLE = new BlockPos(0, 81, 2);
    private static final String DIRECTORY = System.getProperty("horizon.jei.output");
    private static final boolean LOCAL_SIDEBAR = Boolean.getBoolean("horizon.jei.sidebar.local");
    private static final ConcurrentLinkedQueue<JsonObject> PACKETS = new ConcurrentLinkedQueue<>();
    private static final Map<IRecipeLayoutDrawable<?>, JsonArray> INPUTS = new IdentityHashMap<>();
    static volatile IJeiRuntime runtime;
    private static volatile boolean captureTransfer;
    private static String phase = "title";
    private static RecipeType<?> expected;
    private static IRecipeLayoutDrawable<?> drawing;
    private static JsonArray operations;
    private static int initialPointer;
    private static Screen connectionParent;
    private static int joinAttempts;
    private static int sidebarSample;
    private static int sceneSample;
    private static boolean sceneRequested;
    private static Map<String, Object> sceneEvidence;
    private static List<String> sceneSourceIds = List.of();
    private static int drawReferenceSample;
    private static boolean drawReferenceRequested;
    private static boolean drawReferenceDrawing;
    private static Map<String, Object> drawReferenceEvidence;
    private static List<String> drawReferenceIds = List.of();
    private static JsonObject drawReferenceDescriptor;
    private static String drawReferenceMode = "";
    private static Long drawReferenceTick;
    private static final Set<String> AMBIGUOUS_ITEM_KEYS = new HashSet<>();
    private static List<ItemStack> sidebarItems = List.of();
    private static boolean searchReleased;
    private static final List<String> TRANSFER_CASES =
        List.of("furnace-single", "furnace-max", "pot-single", "pot-max");
    private static int transferCase;
    private static int transferStage;
    private static CompletableFuture<?> fixtureCommand;
    private static CompletableFuture<List<List<Object>>> fixtureSlots;
    private static IRecipeLayoutDrawable<?> fixtureRecipe;
    private static Map<String, Integer> fixtureSupplies;
    private static int fixtureMenuSlots;
    private static List<Map<String, Object>> fixtureHandlers;
    private static int fixtureOpenTicks;
    private static int fixtureTicks;
    private static final int OPEN_RETRY_TICKS = 400;


    public JeiProbe() {
        if (DIRECTORY != null) {
            NeoForge.EVENT_BUS.addListener(JeiProbe::tick);
            NeoForge.EVENT_BUS.addListener(JeiProbe::afterFrame);
        }
    }

    private static Path file(String name) {
        return Path.of(DIRECTORY, name);
    }

    private static void write(String name, Object payload) {
        try {
            Path tmp = file(name + ".tmp");
            try (var writer = Files.newBufferedWriter(tmp, StandardCharsets.UTF_8)) {
                JSON.toJson(payload, writer);
            }
            Files.move(tmp, file(name), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } catch (IOException e) {
            throw new IllegalStateException("Could not write JEI probe evidence", e);
        }
    }

    private static void writeSidebarCatalog(Minecraft mc, List<ItemStack> items) {
        try {
            Path tmp = file("sidebar-catalog.json.tmp");
            try (var writer = Files.newBufferedWriter(tmp, StandardCharsets.UTF_8);
                 var json = JSON.newJsonWriter(writer)) {
                json.beginArray();
                for (var stack : items) {
                    JSON.toJson(listEntry(mc, stack), Map.class, json);
                }
                json.endArray();
            }
            Files.move(tmp, file("sidebar-catalog.json"),
                StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } catch (IOException e) {
            throw new IllegalStateException("Could not write JEI probe evidence", e);
        }
    }

    private static void tick(ClientTickEvent.Post event) {
        Minecraft mc = Minecraft.getInstance();
        if (LOCAL_SIDEBAR) {
            if (runtime == null || mc.player == null || mc.level == null) return;
            if ("title".equals(phase)) {
                if (mc.screen != null || mc.getOverlay() != null) return;
                write("joined.json", Map.of("local", mc.hasSingleplayerServer(),
                    "categories", runtime.getRecipeManager().createRecipeCategoryLookup().get().count()));
                phase = "table";
            }
            if (!drawReferenceRequest() && !sceneTick() && !transferFixtureTick(mc)) sidebarTick(mc);
            return;
        }
        if ("title".equals(phase)) {
            if (mc.isGameLoadFinished() && mc.getOverlay() == null && mc.screen instanceof TitleScreen) {
                write("title.json", Map.of("ready", true));
                phase = "connect";
            }
            return;
        }
        if ("connect".equals(phase)) {
            if (Files.exists(file("connect.go"))) {
                connectionParent = mc.screen;
                connect(mc);
                phase = "join";
            }
            return;
        }
        if ("join".equals(phase) && mc.screen instanceof DisconnectedScreen) {
            String diagnostic = "join-disconnect-" + joinAttempts + ".json";
            if (!Files.exists(file(diagnostic))) {
                write(diagnostic, Map.of("title", mc.screen.getTitle().getString()));
                if (joinAttempts < 3) connect(mc);
            }
            return;
        }
        if (runtime == null || mc.player == null || mc.level == null || mc.gameMode == null) return;
        if (Files.exists(file("sidebar.go"))) {
            sidebarTick(mc);
            return;
        }
        if (!"laser".equals(phase) && Files.exists(file("laser.go"))) {
            captureTransfer = false;
            show(IndustrialRecipeTypes.LASER_ORE, ore -> {
                if (ore.rarity.size() < 2) return false;
                initialPointer = ore.pointer;
                return initialPointer < ore.rarity.size() - 1;
            }, "laser");
            return;
        }
        if (!"assembly".equals(phase) && !"laser".equals(phase) && Files.exists(file("assembly.go"))) {
            captureTransfer = false;
            RecipeType<?> type = runtime.getRecipeManager()
                .getRecipeType(ResourceLocation.fromNamespaceAndPath("create", "sequenced_assembly"))
                .orElseThrow(() -> new IllegalStateException("Create Sequenced Assembly category absent"));
            show(type, recipe -> true, "assembly");
            return;
        }
        switch (phase) {
            case "join" -> {
                write("joined.json", Map.of("categories", runtime.getRecipeManager().createRecipeCategoryLookup().get().count()));
                phase = "table";
            }
            case "table" -> {
                if (mc.player.distanceToSqr(Vec3.atCenterOf(TABLE)) < 16
                    && mc.level.getBlockState(TABLE).is(Blocks.CRAFTING_TABLE)
                    && mc.player.getInventory().contains(new ItemStack(Items.OAK_PLANKS))) {
                    mc.gameMode.useItemOn(mc.player, InteractionHand.MAIN_HAND,
                        new BlockHitResult(Vec3.atCenterOf(TABLE), Direction.UP, TABLE, false));
                    phase = "craft-open";
                }
            }
            case "craft-open" -> {
                if (mc.player.containerMenu instanceof CraftingMenu menu && mc.screen != null) {
                    if (menu.getSlot(0).hasItem()) throw new IllegalStateException("Fixture result slot starts occupied");
                    show(RecipeTypes.CRAFTING, recipe -> recipe.id().equals(ResourceLocation.withDefaultNamespace("stick")), "craft");
                    captureTransfer = true;
                }
            }
            case "craft" -> {
                if (mc.player.containerMenu instanceof CraftingMenu menu
                    && menu.getSlot(0).getItem().is(Items.STICK) && menu.getSlot(0).getItem().getCount() == 4
                    && PACKETS.stream().anyMatch(packet -> !packet.get("outbound").getAsBoolean())) {
                    int planks = 0;
                    int occupied = 0;
                    for (int i = 1; i <= 9; i++) {
                        ItemStack stack = menu.getSlot(i).getItem();
                        if (!stack.isEmpty()) occupied++;
                        if (stack.is(Items.OAK_PLANKS)) planks += stack.getCount();
                    }
                    if (occupied != 2 || planks != 2) throw new IllegalStateException("Unexpected grid after transfer");
                    if (PACKETS.stream().noneMatch(packet -> packet.get("outbound").getAsBoolean())) {
                        throw new IllegalStateException("No outgoing JEI transfer observed");
                    }
                    captureTransfer = false;
                    write("transfer.json", Map.of("result", "minecraft:stick", "count", 4,
                        "occupied", occupied, "packets", List.copyOf(PACKETS)));
                    phase = "after-craft";
                }
            }
            default -> { }
        }
    }

    private static boolean transferFixtureTick(Minecraft mc) {
        if (transferCase >= TRANSFER_CASES.size()) return false;
        String test = TRANSFER_CASES.get(transferCase);
        if (!Files.exists(file("xfer-" + test + ".go"))) return false;
        if (++fixtureTicks % 200 == 0) {
            write("xfer-" + test + "-stage.json", Map.of("stage", transferStage, "ticks", fixtureTicks,
                "screen", mc.screen == null ? "none" : mc.screen.getClass().getName(),
                "menu", mc.player.containerMenu.getClass().getName(),
                "block", BuiltInRegistries.BLOCK.getKey(mc.level.getBlockState(TABLE).getBlock()).toString()));
        }
        boolean furnace = test.startsWith("furnace");
        String block = furnace ? "minecraft:furnace" : "farmersdelight:cooking_pot";
        var server = java.util.Objects.requireNonNull(mc.getSingleplayerServer());
        switch (transferStage) {
            case 0 -> {
                if (mc.screen instanceof AbstractContainerScreen<?>) mc.player.closeContainer();
                var manager = runtime.getRecipeManager();
                var type = manager.getRecipeType(ResourceLocation.parse(
                    furnace ? "minecraft:smelting" : "farmersdelight:cooking")).orElseThrow();
                fixtureRecipe = chooseTransferRecipe(type, furnace);
                fixtureSupplies = transferSupplies(fixtureRecipe);
                if (!furnace && fixtureSupplies.size() < 2) {
                    throw new IllegalStateException("Cooking pot fixture needs distinct ingredients");
                }
                fixtureMenuSlots = furnace ? 3 : 9;
                fixtureOpenTicks = 0;
                fixtureCommand = runCommands(server, List.of("gamemode survival @a", "clear @a",
                    "fill -2 80 -2 3 80 3 minecraft:stone", "fill -2 81 -2 3 84 3 minecraft:air",
                    "tp @a 0.5 81 0.5 0 0"));
                transferStage++;
            }
            case 1 -> {
                // The case before leaves the same block and items behind: wait until the client saw them go.
                if (!fixtureCommand.isDone()) return true;
                fixtureCommand.join();
                if (!mc.level.getBlockState(TABLE).isAir()
                    || fixtureSupplies.keySet().stream().anyMatch(id -> mc.player.getInventory().contains(
                        new ItemStack(BuiltInRegistries.ITEM.get(ResourceLocation.parse(id)))))) return true;
                var commands = new ArrayList<String>();
                commands.add("setblock 0 81 2 " + block);
                fixtureSupplies.forEach((item, quantity) -> commands.add("give @a " + item + " " + quantity));
                fixtureCommand = runCommands(server, commands);
                transferStage++;
            }
            case 2 -> {
                if (!fixtureCommand.isDone()) return true;
                fixtureCommand.join();
                if (!mc.player.containerMenu.equals(mc.player.inventoryMenu)
                    || mc.player.distanceToSqr(Vec3.atCenterOf(TABLE)) >= 16
                    || !BuiltInRegistries.BLOCK.getKey(mc.level.getBlockState(TABLE).getBlock()).toString().equals(block)
                    || fixtureSupplies.keySet().stream().anyMatch(id -> !mc.player.getInventory().contains(
                        new ItemStack(BuiltInRegistries.ITEM.get(ResourceLocation.parse(id)))))) return true;
                mc.gameMode.useItemOn(mc.player, InteractionHand.MAIN_HAND,
                    new BlockHitResult(Vec3.atCenterOf(TABLE), Direction.UP, TABLE, false));
                transferStage++;
            }
            case 3 -> {
                var menu = mc.player.containerMenu;
                if (menu == mc.player.inventoryMenu || !(mc.screen instanceof AbstractContainerScreen<?>)) {
                    if (++fixtureOpenTicks % OPEN_RETRY_TICKS == 0) {
                        mc.gameMode.useItemOn(mc.player, InteractionHand.MAIN_HAND,
                            new BlockHitResult(Vec3.atCenterOf(TABLE), Direction.UP, TABLE, false));
                    }
                    return true;
                }
                if (!BuiltInRegistries.MENU.getKey(menu.getType()).toString().equals(block)) {
                    throw new IllegalStateException("Unexpected fixture menu " + menu.getType());
                }
                fixtureHandlers = TransferCatalogProbe.export(runtime, mc.player, menu,
                    fixtureRecipe.getRecipeCategory().getRecipeType(), fixtureRecipe.getRecipe());
                PACKETS.clear();
                captureTransfer = true;
                expected = fixtureRecipe.getRecipeCategory().getRecipeType();
                phase = "xfer-" + test + "-layout";
                showTransferRecipe(fixtureRecipe);
                transferStage++;
            }
            case 4 -> {
                if (PACKETS.stream().noneMatch(packet -> !packet.get("outbound").getAsBoolean())) return true;
                captureTransfer = false;
                int menuId = mc.player.containerMenu.containerId;
                fixtureSlots = server.submit(() -> {
                    var menu = server.getPlayerList().getPlayers().getFirst().containerMenu;
                    if (menu.containerId != menuId) throw new IllegalStateException("Transfer closed the server menu");
                    return machineSlots(menu, fixtureMenuSlots);
                });
                transferStage++;
            }
            case 5 -> {
                if (!fixtureSlots.isDone()) return true;
                write("xfer-" + test + "-result.json", Map.of("menu", block, "supplies", fixtureSupplies,
                    "slots", fixtureSlots.join(), "packets", List.copyOf(PACKETS), "handlers", fixtureHandlers));
                mc.player.closeContainer();
                fixtureRecipe = null;
                fixtureHandlers = null;
                transferCase++;
                transferStage = 0;
                phase = "table";
            }
            default -> throw new IllegalStateException("Unexpected fixture stage " + transferStage);
        }
        return true;
    }

    private static CompletableFuture<?> runCommands(net.minecraft.server.MinecraftServer server, List<String> commands) {
        return server.submit(() -> {
            for (String command : commands) {
                server.getCommands().performPrefixedCommand(server.createCommandSourceStack(), command);
            }
        });
    }

    private static <R> IRecipeLayoutDrawable<R> chooseTransferRecipe(RecipeType<R> type, boolean furnace) {
        var manager = runtime.getRecipeManager();
        var category = manager.getRecipeCategory(type);
        var focus = runtime.getJeiHelpers().getFocusFactory().getEmptyFocusGroup();
        return manager.createRecipeLookup(type).get()
            .map(recipe -> manager.createRecipeLayoutDrawable(category, recipe, focus))
            .flatMap(java.util.Optional::stream)
            .filter(layout -> layout.getSourceRecipeIds().size() == 1)
            .filter(layout -> {
                String id = layout.getSourceRecipeIds().iterator().next().toString();
                if (furnace) return id.equals("minecraft:iron_ingot_from_smelting_raw_iron");
                return layout.getRecipeSlotsView().getSlotViews().stream()
                    .filter(slot -> slot.getRole() == RecipeIngredientRole.OUTPUT)
                    .flatMap(slot -> slot.getItemStacks())
                    .anyMatch(stack -> BuiltInRegistries.ITEM.getKey(stack.getItem()).toString()
                        .equals("farmersdelight:vegetable_soup"));
            })
            .findFirst().orElseThrow(() -> new IllegalStateException("No fixture recipe for " + type.getUid()));
    }

    private static Map<String, Integer> transferSupplies(IRecipeLayoutDrawable<?> layout) {
        var items = new LinkedHashMap<String, Integer>();
        for (var slot : layout.getRecipeSlotsView().getSlotViews()) {
            if (slot.getRole() != RecipeIngredientRole.INPUT || slot.getAllIngredients().findAny().isEmpty()) continue;
            ItemStack item = slot.getItemStacks().filter(stack -> stack.getCount() == 1 && stack.isStackable()
                && ItemStack.isSameItemSameComponents(stack, stack.getItem().getDefaultInstance()))
                .findFirst().orElseThrow(() -> new IllegalStateException("Fixture input needs a plain item stack"));
            items.merge(BuiltInRegistries.ITEM.getKey(item.getItem()).toString(), 4, Integer::sum);
        }
        if (items.isEmpty()) throw new IllegalStateException("Empty transfer fixture");
        return items;
    }

    private static <R> void showTransferRecipe(IRecipeLayoutDrawable<R> layout) {
        runtime.getRecipesGui().showRecipes(layout.getRecipeCategory(), List.of(layout.getRecipe()), List.of());
    }

    private static List<List<Object>> machineSlots(AbstractContainerMenu menu, int count) {
        var slots = new ArrayList<List<Object>>();
        for (int i = 0; i < count; i++) {
            var stack = menu.getSlot(i).getItem();
            if (!stack.isEmpty()) slots.add(List.of(i,
                BuiltInRegistries.ITEM.getKey(stack.getItem()).toString(), stack.getCount()));
        }
        return slots;
    }

    private static void sidebarTick(Minecraft mc) {
        if (!Files.exists(file("sidebar.go"))) return;
        if (!"sidebar".equals(phase)) {
            mc.setScreen(new InventoryScreen(mc.player));
            phase = "sidebar";
        } else if (!searchReleased && Files.exists(file("sidebar-defocus.go"))) {
            ((IngredientListOverlay) runtime.getIngredientListOverlay()).getSearchInputLayer().clearFocus();
            searchReleased = true;
        }
        if (!sidebarItems.isEmpty() && Files.exists(file("recipe-catalog.go"))
                && !Files.exists(file("recipe-catalog-summary.json"))) {
            try {
                write("recipe-transfer-handlers.json", TransferCatalogProbe.export(runtime, mc.player, null, null, null));
                var result = RecipeCatalogProbe.export(runtime, sidebarItems, JeiProbe::itemKey, Path.of(DIRECTORY));
                write("recipe-catalog-summary.json", result);
            } catch (IOException | RuntimeException e) {
                write("recipe-catalog-summary.json", Map.of("error", e.toString()));
                throw new IllegalStateException("Recipe catalog export failed", e);
            }
        }
    }

    private static boolean drawReferenceRequest() {
        var request = file("draw-reference-" + drawReferenceSample + ".go");
        if (drawReferenceRequested || !Files.exists(request)) {
            return drawReferenceRequested || "draw-reference".equals(phase);
        }
        try {
            var data = JSON.fromJson(Files.readString(request), JsonObject.class);
            var uid = ResourceLocation.parse(data.get("category").getAsString());
            var ids = new ArrayList<String>();
            data.getAsJsonArray("source_ids").forEach(id -> ids.add(id.getAsString()));
            var descriptor = data.getAsJsonObject("descriptor");
            drawReferenceMode = data.get("mode").getAsString();
            drawReferenceTick = data.get("tick").getAsLong();
            if (!"draw-reference".equals(phase) || !uid.equals(expected.getUid()) || !ids.equals(drawReferenceIds)
                    || !java.util.Objects.equals(descriptor, drawReferenceDescriptor)) {
                var type = runtime.getRecipeManager().getRecipeType(uid).orElseThrow();
                var layout = chooseSceneRecipe(type, ids, descriptor);
                boolean entering = !"draw-reference".equals(phase);
                expected = type;
                drawReferenceIds = List.copyOf(ids);
                drawReferenceDescriptor = descriptor;
                phase = "draw-reference";
                if (entering) {
                    freezeAtlasAnimations();
                }
                showTransferRecipe(layout);
            }
            drawReferenceRequested = true;
            return true;
        } catch (IOException e) {
            throw new IllegalStateException("Could not read JEI draw reference request", e);
        }
    }

    private static void freezeAtlasAnimations() {
        var textures = Minecraft.getInstance().getTextureManager();
        for (var location : List.of(TextureAtlas.LOCATION_BLOCKS,
                ResourceLocation.withDefaultNamespace("textures/atlas/gui.png"))) {
            if (textures.getTexture(location, null) instanceof TextureAtlas atlas) {
                atlas.tick();
            }
        }
    }

    public static boolean inDrawReferencePhase() {
        return "draw-reference".equals(phase);
    }

    public static boolean drawReferenceMode(String mode) {
        return drawReferenceDrawing && mode.equals(drawReferenceMode);
    }

    static Long drawReferenceTick() {
        return drawReferenceDrawing ? drawReferenceTick : null;
    }

    private static boolean sceneTick() {
        var request = file("scene-" + sceneSample + ".go");
        if (sceneRequested || !Files.exists(request)) return sceneRequested || "scene".equals(phase);
        try {
            var data = JSON.fromJson(Files.readString(request), JsonObject.class);
            var uid = ResourceLocation.parse(data.get("category").getAsString());
            var ids = new ArrayList<String>();
            data.getAsJsonArray("source_ids").forEach(id -> ids.add(id.getAsString()));
            SceneCapture.referenceFrame(data.get("tick").getAsFloat(), data.get("hidden").getAsBoolean());
            if (!"scene".equals(phase) || !uid.equals(expected.getUid()) || !ids.equals(sceneSourceIds)) {
                var type = runtime.getRecipeManager().getRecipeType(uid).orElseThrow();
                var layout = chooseSceneRecipe(type, ids);
                expected = type;
                sceneSourceIds = List.copyOf(ids);
                phase = "scene";
                showTransferRecipe(layout);
            }
            sceneRequested = true;
            return true;
        } catch (IOException e) {
            throw new IllegalStateException("Could not read JEI scene request", e);
        }
    }

    private static <R> IRecipeLayoutDrawable<R> chooseSceneRecipe(RecipeType<R> type, List<String> ids) {
        return chooseSceneRecipe(type, ids, null);
    }

    private static <R> IRecipeLayoutDrawable<R> chooseSceneRecipe(RecipeType<R> type, List<String> ids,
                                                                 JsonObject descriptor) {
        var manager = runtime.getRecipeManager();
        var category = manager.getRecipeCategory(type);
        var focus = runtime.getJeiHelpers().getFocusFactory().getEmptyFocusGroup();
        var matches = manager.createRecipeLookup(type).get()
            .map(recipe -> manager.createRecipeLayoutDrawable(category, recipe, focus))
            .flatMap(java.util.Optional::stream)
            .filter(layout -> layout.getSourceRecipeIds().stream().map(Object::toString).toList().equals(ids));
        if (descriptor == null) {
            return matches.findFirst().orElseThrow(() -> new IllegalStateException("Missing scene recipe " + ids));
        }
        var matchingLayouts = matches.filter(layout -> descriptor.equals(
            JSON.toJsonTree(RecipeCatalogProbe.describeLayout(layout)))).limit(2).toList();
        if (matchingLayouts.size() != 1) {
            throw new IllegalStateException("Expected one layout for " + descriptor + ", found " + matchingLayouts.size());
        }
        return matchingLayouts.getFirst();
    }

    private static void afterFrame(RenderFrameEvent.Post event) {
        if (drawReferenceRequested && drawReferenceEvidence != null) {
            write("draw-reference-" + drawReferenceSample + ".json", drawReferenceEvidence);
            drawReferenceEvidence = null;
            drawReferenceRequested = false;
            drawReferenceSample++;
        }
        if (sceneRequested && sceneEvidence != null) {
            write("scene-" + sceneSample + ".json", sceneEvidence);
            sceneEvidence = null;
            sceneRequested = false;
            sceneSample++;
        }
        if ("sidebar".equals(phase) && Files.exists(file("sidebar-" + sidebarSample + ".go"))
                && captureSidebar(Minecraft.getInstance())) {
            sidebarSample++;
        }
    }

    private static void connect(Minecraft mc) {
        String address = "127.0.0.1:25565";
        joinAttempts++;
        ConnectScreen.startConnecting(connectionParent, mc, ServerAddress.parseString(address),
            new ServerData("Private JEI test", address, ServerData.Type.OTHER), false, null);
    }

    private static String baseItemKey(ItemStack stack) {
        var helper = runtime.getIngredientManager().getIngredientHelper(VanillaTypes.ITEM_STACK);
        return helper.getUniqueId(stack, UidContext.Ingredient);
    }

    private static String itemKey(ItemStack stack) {
        var key = baseItemKey(stack);
        if (!AMBIGUOUS_ITEM_KEYS.contains(key)) return key;
        var sb = new StringBuilder();
        writeCanonicalTag(sb, stack.copyWithCount(1).save(Minecraft.getInstance().level.registryAccess()));
        try {
            var digest = MessageDigest.getInstance("SHA-256").digest(sb.toString().getBytes(StandardCharsets.UTF_8));
            return key + "|" + HexFormat.of().formatHex(digest);
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static void writeCanonicalTag(StringBuilder out, Tag value) {
        if (value instanceof CompoundTag compound) {
            out.append('{');
            for (String key : compound.getAllKeys().stream().sorted().toList()) {
                out.append(key.length()).append(':').append(key);
                writeCanonicalTag(out, compound.get(key));
            }
            out.append('}');
        } else if (value instanceof ListTag list) {
            out.append('[');
            for (Tag entry : list) writeCanonicalTag(out, entry);
            out.append(']');
        } else {
            var text = value.toString();
            out.append(value.getId()).append(':').append(text.length()).append(':').append(text);
        }
    }

    private static Map<String, Object> listEntry(Minecraft mc, ItemStack stack) {
        var manager = runtime.getIngredientManager();
        var helper = manager.getIngredientHelper(VanillaTypes.ITEM_STACK);
        var config = Internal.getClientConfigs().getIngredientFilterConfig();
        var typed = manager.createTypedIngredient(VanillaTypes.ITEM_STACK, stack).orElseThrow();
        var info = ListElementInfo.create(typed, manager, config, runtime.getJeiHelpers().getModIdHelper());
        var id = BuiltInRegistries.ITEM.getKey(stack.getItem()).toString();
        var mod = helper.getDisplayModId(stack);
        var name = ModList.get().getModContainerById(mod)
            .map(container -> container.getModInfo().getDisplayName()).orElse(mod);
        return Map.of("key", itemKey(stack), "id", id, "name", helper.getDisplayName(stack),
            "mod", mod, "mod_name", name, "tags", info.getTagStrings(manager),
            "aliases", info.getNames(), "tooltip", info.getTooltipStrings(config, manager),
            "mod_terms", info.getModNames(config), "stack",
            stack.getComponentsPatch().isEmpty() ? "" : stack.save(mc.level.registryAccess()).toString());
    }

    private static boolean captureSidebar(Minecraft mc) {
        if (mc.screen == null) return false;
        var filter = runtime.getIngredientFilter();
        var overlay = (IngredientListOverlay) runtime.getIngredientListOverlay();
        var bookmarks = (BookmarkOverlay) runtime.getBookmarkOverlay();
        var screen = runtime.getScreenHelper().getGuiProperties(mc.screen).orElse(null);
        if (screen == null || !overlay.isListDisplayed()) return false;
        var visible = overlay.getVisibleIngredients(VanillaTypes.ITEM_STACK);
        var filtered = filter.getFilteredItemStacks();
        var window = mc.getWindow();
        var width = window.getGuiScaledWidth();
        var height = window.getGuiScaledHeight();
        if (sidebarSample == 0) {
            sidebarItems = List.copyOf(filtered);
            var seen = new HashSet<String>();
            for (var stack : filtered) {
                var key = baseItemKey(stack);
                if (!seen.add(key)) AMBIGUOUS_ITEM_KEYS.add(key);
            }
            writeSidebarCatalog(mc, sidebarItems);
        }
        var data = new JsonObject();
        data.addProperty("query", filter.getFilterText());
        data.addProperty("focus", overlay.hasKeyboardFocus());
        data.add("sizes", JSON.toJsonTree(List.of(window.getWidth(), window.getHeight(), width, height)));
        data.add("container", JSON.toJsonTree(List.of(screen.guiLeft(), screen.guiTop(), screen.guiXSize(), screen.guiYSize())));
        data.add("visible", JSON.toJsonTree(visible.stream().map(JeiProbe::itemKey).toList()));
        data.add("filtered", JSON.toJsonTree(filtered.stream().map(JeiProbe::itemKey).toList()));
        data.add("first_item", JSON.toJsonTree(firstHit(screen.guiRight(), width, height,
            (x, y) -> overlay.getIngredientUnderMouse(x, y).findFirst().isPresent())));
        data.add("first_bookmark", JSON.toJsonTree(firstHit(0, screen.guiLeft(), height,
            (x, y) -> bookmarks.getIngredientUnderMouse(x, y).findFirst().isPresent())));
        data.addProperty("hovered", overlay.getIngredientUnderMouse().flatMap(ITypedIngredient::getItemStack)
            .map(JeiProbe::itemKey).orElse(""));
        data.addProperty("bookmark_hovered", bookmarks.getIngredientUnderMouse().flatMap(ITypedIngredient::getItemStack)
            .map(JeiProbe::itemKey).orElse(""));
        write("sidebar-" + sidebarSample + ".json", data);
        return true;
    }

    private static List<Integer> firstHit(int start, int end, int height,
            java.util.function.BiPredicate<Integer, Integer> hit) {
        for (int y = 3; y < height - 28; y += 2) {
            for (int x = start + 2; x < end; x += 2) {
                if (hit.test(x, y)) return List.of(x, y, 1, 1);
            }
        }
        return List.of();
    }

    private static <R> void show(RecipeType<R> type, Predicate<R> selected, String next) {
        var manager = runtime.getRecipeManager();
        var category = manager.getRecipeCategory(type);
        R recipe = manager.createRecipeLookup(type).get().filter(selected).findFirst()
            .orElseThrow(() -> new IllegalStateException("No representative recipe for " + type.getUid()));
        expected = type;
        phase = next;
        INPUTS.clear();
        runtime.getRecipesGui().showRecipes(category, List.of(recipe), List.of());
    }

    private static boolean matches(IRecipeLayoutDrawable<?> layout) {
        return DIRECTORY != null && expected != null && expected.equals(layout.getRecipeCategory().getRecipeType());
    }

    public static void beginDraw(IRecipeLayoutDrawable<?> layout) {
        drawing = null;
        operations = null;
        drawReferenceDrawing = "draw-reference".equals(phase) && matches(layout);
        SceneCapture.referenceDrawing("scene".equals(phase) && matches(layout));
        if (matches(layout) && ("craft".equals(phase) || "assembly".equals(phase) || "laser".equals(phase) || phase.startsWith("xfer-"))) {
            drawing = layout;
            operations = new JsonArray();
        }
    }

    public static boolean recording() {
        return operations != null && operations.size() < 256;
    }

    public static void operation(GuiGraphics graphics, String op, Object... args) {
        JsonObject call = new JsonObject();
        call.addProperty("op", op);
        call.add("args", JSON.toJsonTree(args));
        call.add("pose", JSON.toJsonTree(graphics.pose().last().pose().get(new float[16])));
        operations.add(call);
    }

    public static void inputArea(IRecipeLayoutDrawable<?> layout, IJeiInputHandler handler) {
        if (matches(layout) && "laser".equals(phase)
            && handler.getClass().getName().endsWith("LaserDrillOreCategory$ClickHandler")) {
            var area = handler.getArea();
            INPUTS.computeIfAbsent(layout, ignored -> new JsonArray())
                .add(JSON.toJsonTree(List.of(area.left(), area.top(), area.width(), area.height())));
        }
    }

    public static void endDraw(IRecipeLayoutDrawable<?> layout) {
        if (drawReferenceDrawing && drawReferenceRequested) {
            var bounds = layout.getRect();
            var window = Minecraft.getInstance().getWindow();
            drawReferenceEvidence = new LinkedHashMap<>(Map.of("category", expected.getUid().toString(), "source_ids",
                layout.getSourceRecipeIds().stream().map(Object::toString).toList(),
                "bounds", List.of(bounds.getX(), bounds.getY(), bounds.getWidth(), bounds.getHeight()),
                "sizes", List.of(window.getWidth(), window.getHeight(), window.getGuiScaledWidth(), window.getGuiScaledHeight()),
                "tick", drawReferenceTick, "mode", drawReferenceMode));
            if (drawReferenceDescriptor != null) {
                drawReferenceEvidence.put("descriptor", RecipeCatalogProbe.describeLayout(layout));
            }
        }
        drawReferenceDrawing = false;
        SceneCapture.referenceDrawing(false);
        if ("scene".equals(phase) && matches(layout) && sceneRequested) {
            var bounds = layout.getRect();
            var window = Minecraft.getInstance().getWindow();
            sceneEvidence = Map.of("category", expected.getUid().toString(), "source_ids",
                layout.getSourceRecipeIds().stream().map(Object::toString).toList(),
                "bounds", List.of(bounds.getX(), bounds.getY(), bounds.getWidth(), bounds.getHeight()),
                "sizes", List.of(window.getWidth(), window.getHeight(), window.getGuiScaledWidth(), window.getGuiScaledHeight()));
        }
        if (drawing != layout) return;
        JsonArray calls = operations;
        drawing = null;
        operations = null;
        String name = phase;
        if ("laser".equals(phase) && layout.getRecipe() instanceof LaserDrillOreRecipe ore
            && ore.pointer == initialPointer + 1) name = "laser-after";
        if (Files.exists(file(name + ".json"))) return;
        var bounds = layout.getRect();
        var button = layout.getRecipeTransferButtonArea();
        var window = Minecraft.getInstance().getWindow();
        JsonObject sample = new JsonObject();
        sample.addProperty("category", expected.getUid().toString());
        sample.add("source_ids", JSON.toJsonTree(layout.getSourceRecipeIds().stream().map(Object::toString).toList()));
        sample.add("bounds", JSON.toJsonTree(List.of(bounds.getX(), bounds.getY(), bounds.getWidth(), bounds.getHeight())));
        sample.add("sizes", JSON.toJsonTree(List.of(window.getScreenWidth(), window.getScreenHeight(),
            window.getGuiScaledWidth(), window.getGuiScaledHeight())));
        sample.add("transfer_button", JSON.toJsonTree(List.of(bounds.getX() + button.getX(), bounds.getY() + button.getY(),
            button.getWidth(), button.getHeight())));
        JsonArray slots = new JsonArray();
        for (var slot : layout.getRecipeSlotsView().getSlotViews()) {
            JsonObject entry = new JsonObject();
            entry.addProperty("role", slot.getRole().name());
            if (slot instanceof IRecipeSlotDrawable drawable) {
                var rect = drawable.getRect();
                entry.add("rect", JSON.toJsonTree(List.of(rect.getX(), rect.getY(), rect.getWidth(), rect.getHeight())));
            }
            entry.add("ingredients", JSON.toJsonTree(slot.getAllIngredients().map(JeiProbe::ingredient).toList()));
            slots.add(entry);
        }
        sample.add("slots", slots);
        sample.add("draw", calls);
        if (layout.getRecipe() instanceof LaserDrillOreRecipe ore) {
            sample.addProperty("rarity_pointer", ore.pointer);
            sample.addProperty("rarity_count", ore.rarity.size());
            var handlers = INPUTS.get(layout);
            if (handlers != null) sample.add("input_rects", handlers);
        }
        write(name + ".json", sample);
    }

    static <T> Map<String, Object> ingredient(ITypedIngredient<T> typed) {
        var helper = runtime.getIngredientManager().getIngredientHelper(typed.getType());
        T value = typed.getIngredient();
        var fields = Map.<String, Object>of("id", helper.getResourceLocation(value).toString(),
            "amount", helper.getAmount(value), "type", typed.getType().getUid(), "name", helper.getDisplayName(value));
        if (value instanceof ItemStack stack
                && !ItemStack.isSameItemSameComponents(stack, stack.getItem().getDefaultInstance())) {
            var potion = stack.get(DataComponents.POTION_CONTENTS);
            String subtype = "@unsupported";
            if (potion != null && potion.customColor().isEmpty() && potion.customEffects().isEmpty()) {
                subtype = potion.potion().flatMap(holder -> holder.unwrapKey())
                    .map(key -> key.location().toString()).orElse(subtype);
            }
            var variant = new HashMap<>(fields);
            variant.put("transfer_subtype", subtype);
            return variant;
        }
        if (value instanceof FluidStack fluid && !fluid.isEmpty()) {
            var extension = IClientFluidTypeExtensions.of(fluid.getFluid());
            var texture = extension.getStillTexture(fluid);
            if (texture != null) {
                var rendered = new HashMap<>(fields);
                rendered.put("fluid_visual", Map.of("texture", texture.toString(),
                    "tint", Integer.toUnsignedLong(extension.getTintColor(fluid))));
                return rendered;
            }
        }
        return fields;
    }

    public static void transferPacket(CustomPacketPayload payload, boolean outbound) {
        if (!captureTransfer || !(payload instanceof PacketRecipeTransferResult
            || payload instanceof PacketRecipeTransferWithResult || payload instanceof PacketRecipeTransferCountedWithResult)) return;
        var world = Minecraft.getInstance().level;
        if (world == null) return;
        var buf = new RegistryFriendlyByteBuf(Unpooled.buffer(), world.registryAccess());
        try {
            if (payload instanceof PacketRecipeTransferWithResult request) request.streamCodec().encode(buf, request);
            if (payload instanceof PacketRecipeTransferCountedWithResult request) request.streamCodec().encode(buf, request);
            if (payload instanceof PacketRecipeTransferResult response) response.streamCodec().encode(buf, response);
            byte[] body = new byte[buf.readableBytes()];
            buf.readBytes(body);
            JsonObject packet = new JsonObject();
            packet.addProperty("outbound", outbound);
            packet.addProperty("id", payload.type().id().toString());
            packet.addProperty("codec_body_base64", Base64.getEncoder().encodeToString(body));
            PACKETS.add(packet);
        } finally {
            buf.release();
        }
    }
}
