package qa.horizon.jei;

import com.google.common.collect.Table;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Modifier;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import mezz.jei.api.recipe.RecipeType;
import mezz.jei.api.recipe.transfer.IRecipeTransferHandler;
import mezz.jei.api.recipe.transfer.IRecipeTransferInfo;
import mezz.jei.api.recipe.transfer.IUniversalRecipeTransferHandler;
import mezz.jei.api.runtime.IJeiRuntime;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.inventory.AbstractContainerMenu;
import net.minecraft.world.inventory.MenuType;
import net.minecraft.world.inventory.Slot;

/** Private snapshot of the handler registry, including handlers that implement their own transfer. */
final class TransferCatalogProbe {
    private TransferCatalogProbe() {}

    static List<Map<String, Object>> export(IJeiRuntime runtime, Player player,
                                             AbstractContainerMenu open, RecipeType<?> openCategory, Object openRecipe) {
        Object manager = call(runtime, "getRecipeTransferManager");
        if (manager == null) {
            manager = fields(runtime).stream()
                .filter(field -> field.getType().getSimpleName().contains("RecipeTransferManager"))
                .map(field -> read(field, runtime)).findFirst().orElse(null);
        }
        if (manager == null) throw new IllegalStateException("JEI transfer manager unavailable");
        var probe = new Collector(runtime, player, open, openCategory, openRecipe);
        probe.visit(manager, null, null, 0);
        if (probe.rows.isEmpty()) throw new IllegalStateException("JEI transfer registry was empty");
        probe.rows.sort(Comparator.comparing(row -> row.get("category") + "/" + row.get("menu")
            + "/" + row.get("handler")));
        return probe.rows;
    }

    private static final class Collector {
        final IJeiRuntime runtime;
        final Player player;
        final AbstractContainerMenu open;
        final Object openRecipe;
        final RecipeType<?> openCategory;
        final Set<Object> seen = Collections.newSetFromMap(new IdentityHashMap<>());
        final List<Map<String, Object>> rows = new ArrayList<>();

        Collector(IJeiRuntime runtime, Player player, AbstractContainerMenu open,
                  RecipeType<?> openCategory, Object openRecipe) {
            this.runtime = runtime;
            this.player = player;
            this.open = open;
            this.openCategory = openCategory;
            this.openRecipe = openRecipe;
        }

        void visit(Object value, MenuType<?> menu, RecipeType<?> category, int depth) {
            if (value == null || depth > 8) return;
            // A handler can be shared by several category entries.
            if (value instanceof IRecipeTransferHandler<?, ?>
                    || value instanceof IUniversalRecipeTransferHandler) {
                var row = describe(value, menu, category);
                if (!rows.contains(row)) rows.add(row);
                return;
            }
            if (!seen.add(value)) return;
            if (value instanceof Table<?, ?, ?> table) {
                for (var cell : table.cellSet()) {
                    Object key = cell.getRowKey();
                    Object column = cell.getColumnKey();
                    visit(cell.getValue(), menuKey(column, menuKey(key, menu)),
                        categoryKey(column, categoryKey(key, category)), depth + 1);
                }
            } else if (value instanceof Map<?, ?> entries) {
                entries.forEach((key, entry) ->
                    visit(entry, menuKey(key, menu), categoryKey(key, category), depth + 1));
            } else if (value instanceof Iterable<?> entries) {
                for (var entry : entries) visit(entry, menu, category, depth + 1);
            } else if (value instanceof Optional<?> option) {
                visit(option.orElse(null), menu, category, depth + 1);
            } else if (depth == 0 || value.getClass().getName().startsWith("mezz.jei.")
                    && value.getClass().getSimpleName().contains("Transfer")) {
                for (var field : fields(value)) visit(read(field, value), menu, category, depth + 1);
            }
        }

        Map<String, Object> describe(Object handler, MenuType<?> registeredMenu, RecipeType<?> registeredCategory) {
            var row = new LinkedHashMap<String, Object>();
            var klass = handler.getClass();
            Object containerClass = call(handler, "getContainerClass");
            var menu = menuKey(call(handler, "getMenuType"), registeredMenu);
            var category = categoryKey(call(handler, "getRecipeType"), registeredCategory);
            row.put("handler", klass.getName());
            row.put("menu_class", containerClass instanceof Class<?> type ? type.getName() : "");
            row.put("category", category == null ? "*" : category.getUid().toString());
            // The inventory menu deliberately has no MenuType.
            boolean inventory = containerClass == player.inventoryMenu.getClass();
            if (menu == null && !inventory && open != null
                    && containerClass instanceof Class<?> type && type.isInstance(open)) {
                menu = open.getType();
            }
            row.put("menu", inventory ? "inventory" :
                menu == null ? null : BuiltInRegistries.MENU.getKey(menu).toString());

            if (klass.getName().equals("com.simibubi.create.compat.jei.BlueprintTransferHandler")) {
                row.put("path", "create_blueprint");
                row.put("menu", "create:crafting_blueprint");
                row.put("channel", createPacketId("BLUEPRINT_COMPLETE_RECIPE"));
                row.put("recipe_slots", List.of(36, 37, 38, 39, 40, 41, 42, 43, 44));
                row.put("inventory_slots", List.of());
            } else if (klass.getName().equals("com.simibubi.create.compat.jei.StockKeeperTransferHandler")) {
                row.put("path", "client_screen");
            } else if (klass.getName().startsWith("mezz.jei.")
                    && klass.getSimpleName().equals("BasicRecipeTransferHandler")) {
                row.put("path", "jei_basic");
                Object info = fields(handler).stream().map(field -> read(field, handler))
                    .filter(IRecipeTransferInfo.class::isInstance).findFirst().orElse(null);
                if (info == null) return row;
                row.put("transfer_info", info.getClass().getName());
                row.put("fixed_slots", info.getClass().getName().startsWith("mezz.jei.")
                    && info.getClass().getSimpleName().equals("BasicRecipeTransferInfo"));

                row.put("unit_channel", "jei:recipe_transfer_with_result");
                try {
                    boolean useOpen = open != null && containerClass instanceof Class<?> type && type.isInstance(open)
                        && (menu == null || menu == open.getType());
                    AbstractContainerMenu sample = useOpen ? open : inventory ? player.inventoryMenu :
                        menu == null ? null : menu.create(0, player.getInventory());
                    if (sample == null) return row;
                    Object recipe = useOpen && openRecipe != null && category != null
                            && category.equals(openCategory)
                        ? openRecipe : firstRecipe(category);
                    row.put("recipe_slots", slots(info, "getRecipeSlots", sample, recipe));
                    row.put("inventory_slots", slots(info, "getInventorySlots", sample, recipe));
                    Object complete = call(info, "requireCompleteSets", sample, recipe);
                    row.put("require_complete_sets", !(complete instanceof Boolean flag) || flag);
                } catch (RuntimeException error) {
                    row.put("mapping_error", error.getClass().getSimpleName());
                }
            } else {
                String transport = switch (klass.getName()) {
                    case "com.hollingsworth.arsnouveau.client.jei.CraftingTerminalTransferHandler" ->
                        "ClientTransferHandlerPacket";
                    case "com.klikli_dev.occultism.integration.jei.impl.StorageControllerRecipeTransferHandler" ->
                        "MessageSetRecipeByID or MessageSetRecipe";
                    case "com.tom.storagemod.jei.CraftingTerminalTransferHandler" -> "IAutoFillTerminal.sendMessage";
                    default -> null;
                };
                if (transport != null) row.put("transport", transport);
                row.put("path", klass.getName().startsWith("mezz.jei.") ? "jei_custom" : "mod_custom");
            }
            return row;
        }

        private <R> Object firstRecipe(RecipeType<R> category) {
            return category == null ? null : runtime.getRecipeManager().createRecipeLookup(category)
                .get().findFirst().orElse(null);
        }
    }

    private static MenuType<?> menuKey(Object value, MenuType<?> fallback) {
        if (value instanceof Optional<?> option) value = option.orElse(null);
        return value instanceof MenuType<?> found ? found : fallback;
    }

    private static RecipeType<?> categoryKey(Object value, RecipeType<?> fallback) {
        if (value instanceof Optional<?> option) value = option.orElse(null);
        return value instanceof RecipeType<?> found ? found : fallback;
    }

    private static List<Integer> slots(Object info, String method, AbstractContainerMenu menu, Object recipe) {
        Object result = call(info, method, menu, recipe);
        if (!(result instanceof List<?> slots)) throw new IllegalStateException(method + " did not return slots");
        return slots.stream().map(slot -> ((Slot) slot).index).toList();
    }

    private static List<Field> fields(Object value) {
        var fields = new ArrayList<Field>();
        for (Class<?> type = value.getClass(); type != null && type.getName().startsWith("mezz.jei.");
             type = type.getSuperclass()) {
            for (var field : type.getDeclaredFields()) {
                if (!Modifier.isStatic(field.getModifiers())) fields.add(field);
            }
        }
        return fields;
    }

    private static Object read(Field field, Object owner) {
        try {
            return field.trySetAccessible() ? field.get(owner) : null;
        } catch (IllegalAccessException e) {
            throw new IllegalStateException(field.getName(), e);
        }
    }

    /** The transfer-info API has used both menu-only and menu-and-recipe slot methods. */
    private static Object call(Object target, String name, Object... args) {
        for (int count = args.length; count >= 0; count--) {
            for (var method : target.getClass().getMethods()) {
                if (!method.getName().equals(name) || method.getParameterCount() != count) continue;
                var types = method.getParameterTypes();
                boolean compatible = true;
                for (int i = 0; i < count; i++) {
                    if (args[i] == null ? types[i].isPrimitive() : !types[i].isInstance(args[i])) {
                        compatible = false;
                        break;
                    }
                }
                if (!compatible || !method.trySetAccessible()) continue;
                try {
                    return method.invoke(target, java.util.Arrays.copyOf(args, count));
                } catch (IllegalAccessException e) {
                    throw new IllegalStateException(name, e);
                } catch (InvocationTargetException e) {
                    throw new IllegalStateException(name, e.getCause());
                }
            }
        }
        return null;
    }

    /** Create's packet types come from catnip, which the probe does not compile against. */
    private static String createPacketId(String name) {
        try {
            Class<?> packets = Class.forName("com.simibubi.create.AllPackets");
            Object entry = packets.getField(name).get(null);
            Object type = packets.getMethod("getType").invoke(entry);
            return type.getClass().getMethod("id").invoke(type).toString();
        } catch (ReflectiveOperationException error) {
            throw new IllegalStateException("Create packet " + name + " has no readable id", error);
        }
    }
}
