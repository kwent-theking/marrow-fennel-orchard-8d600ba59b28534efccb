package qa.horizon.jei.mixin;

import net.minecraft.client.gui.Font;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.renderer.RenderType;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.util.FormattedCharSequence;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.Level;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import qa.horizon.jei.DrawCapture;
import qa.horizon.jei.JeiProbe;

@Mixin(GuiGraphics.class)
abstract class GraphicsMixin {
    @Inject(method = "blit(Lnet/minecraft/resources/ResourceLocation;IIFFIIII)V", at = @At("HEAD"), remap = false)
    private void blit(ResourceLocation texture, int x, int y, float u, float v, int w, int h,
                      int textureW, int textureH, CallbackInfo ci) {
        if (JeiProbe.recording()) {
            JeiProbe.operation((GuiGraphics) (Object) this, "blit", texture.toString(), x, y, u, v, w, h, textureW, textureH);
        }
    }

    @Inject(method = "blitSprite(Lnet/minecraft/resources/ResourceLocation;IIII)V", at = @At("HEAD"), remap = false)
    private void sprite(ResourceLocation sprite, int x, int y, int w, int h, CallbackInfo ci) {
        if (JeiProbe.recording()) {
            JeiProbe.operation((GuiGraphics) (Object) this, "sprite", sprite.toString(), x, y, w, h);
        }
    }

    @Inject(method = {"renderItem(Lnet/minecraft/world/item/ItemStack;II)V",
        "renderFakeItem(Lnet/minecraft/world/item/ItemStack;II)V"}, at = @At("HEAD"), remap = false)
    private void item(ItemStack stack, int x, int y, CallbackInfo ci) {
        if (JeiProbe.recording()) {
            JeiProbe.operation((GuiGraphics) (Object) this, "item", BuiltInRegistries.ITEM.getKey(stack.getItem()).toString(), x, y, stack.getCount());
        }
    }

    @Inject(method = "drawString(Lnet/minecraft/client/gui/Font;Ljava/lang/String;IIIZ)I", at = @At("HEAD"), remap = false)
    private void text(Font font, String text, int x, int y, int color, boolean shadow, CallbackInfoReturnable<Integer> ci) {
        if (JeiProbe.recording()) {
            JeiProbe.operation((GuiGraphics) (Object) this, "text", text, x, y, color, shadow);
        }
    }

    // Catalog export only (DrawCapture.active()): record the call instead of
    // drawing it. Optional injections: a missed one leaves the recipe's
    // batched draws to BufferSourceMixin, which keeps its slot preview.

    @Inject(method = "drawString(Lnet/minecraft/client/gui/Font;Ljava/lang/String;IIIZ)I", at = @At("HEAD"),
        cancellable = true, require = 0, remap = false)
    private void exportText(Font font, String text, int x, int y, int color, boolean shadow,
                            CallbackInfoReturnable<Integer> ci) {
        if (DrawCapture.active() && text != null) {
            DrawCapture.text((GuiGraphics) (Object) this, font, text, x, y, color, shadow);
            ci.setReturnValue(x + font.width(text));
        }
    }

    @Inject(method = "drawString(Lnet/minecraft/client/gui/Font;Lnet/minecraft/util/FormattedCharSequence;IIIZ)I",
        at = @At("HEAD"), cancellable = true, require = 0, remap = false)
    private void exportSequence(Font font, FormattedCharSequence text, int x, int y, int color, boolean shadow,
                                CallbackInfoReturnable<Integer> ci) {
        if (DrawCapture.active()) {
            DrawCapture.text((GuiGraphics) (Object) this, font, text, x, y, color, shadow);
            ci.setReturnValue(x + font.width(text));
        }
    }

    @Inject(method = "renderItem(Lnet/minecraft/world/entity/LivingEntity;Lnet/minecraft/world/level/Level;Lnet/minecraft/world/item/ItemStack;IIII)V",
        at = @At("HEAD"), cancellable = true, require = 0, remap = false)
    private void exportItem(LivingEntity entity, Level level, ItemStack stack, int x, int y, int seed, int guiOffset,
                            CallbackInfo ci) {
        if (DrawCapture.active()) {
            if (!stack.isEmpty()) DrawCapture.item((GuiGraphics) (Object) this, stack, x, y);
            ci.cancel();
        }
    }

    // Horizon draws an item's count and bars with the item itself.
    @Inject(method = "renderItemDecorations(Lnet/minecraft/client/gui/Font;Lnet/minecraft/world/item/ItemStack;IILjava/lang/String;)V",
        at = @At("HEAD"), cancellable = true, require = 0, remap = false)
    private void exportDecorations(Font font, ItemStack stack, int x, int y, String text, CallbackInfo ci) {
        if (DrawCapture.active()) ci.cancel();
    }

    @Inject(method = "enableScissor(IIII)V", at = @At("HEAD"), cancellable = true, remap = false)
    private void exportScissorPush(int left, int top, int right, int bottom, CallbackInfo ci) {
        if (DrawCapture.active()) {
            DrawCapture.pushScissor(left, top, right, bottom);
            ci.cancel();
        } else if (JeiProbe.drawReferenceMode("no_scissor")) {
            ci.cancel();
        }
    }

    @Inject(method = "disableScissor()V", at = @At("HEAD"), cancellable = true, remap = false)
    private void exportScissorPop(CallbackInfo ci) {
        if (DrawCapture.active()) {
            DrawCapture.popScissor();
            ci.cancel();
        } else if (JeiProbe.drawReferenceMode("no_scissor")) {
            ci.cancel();
        }
    }

    @Inject(method = "containsPointInScissor(II)Z", at = @At("HEAD"), cancellable = true, remap = false)
    private void exportScissorContains(int x, int y, CallbackInfoReturnable<Boolean> ci) {
        if (DrawCapture.active()) ci.setReturnValue(DrawCapture.containsPoint(x, y));
    }

    @Inject(method = "fillGradient(Lnet/minecraft/client/renderer/RenderType;IIIIIII)V",
        at = @At("HEAD"), cancellable = true, remap = false)
    private void exportGradient(RenderType type, int x1, int y1, int x2, int y2, int z, int top, int bottom,
                                CallbackInfo ci) {
        if (type != RenderType.gui()) return;
        if (DrawCapture.active()) {
            DrawCapture.gradient((GuiGraphics) (Object) this, x1, y1, x2, y2, top, bottom);
            ci.cancel();
        } else if (JeiProbe.drawReferenceMode("no_gradient")) {
            ci.cancel();
        }
    }

    @Inject(method = "fill(Lnet/minecraft/client/renderer/RenderType;IIIIII)V", at = @At("HEAD"),
        cancellable = true, require = 0, remap = false)
    private void exportFill(RenderType type, int x1, int y1, int x2, int y2, int z, int color, CallbackInfo ci) {
        if (DrawCapture.active() && type == RenderType.gui()) {
            DrawCapture.fill((GuiGraphics) (Object) this, x1, y1, x2, y2, color);
            ci.cancel();
        }
    }
}
